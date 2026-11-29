"""One gnoc code session: a gnoc chat agent driven over a JSON-lines pipe.

The supervisor (sessions.py) starts this file with gnoc chat's own Python (its private venv), one process
per session. That is not a convenience: gnoc chat keeps its agent state in process-wide module globals, so two
sessions in one process would share a goal, a repo and an approval hook. The messenger gateway runs one turn at
a time per process for the same reason.

The turn goes through gnoc_gateway.runner.AgentRunner, the same seam the Telegram/Slack/Signal gateway uses, so
every gate gnoc chat has (approval engine, deny rules, scope gate, secret redaction, the plugin add-only check)
runs exactly as it does there. This file adds no gate of its own and removes none; it only carries the user's
yes or no to the remote-approver hook, and a yes reaches the engine only as the literal True.

Protocol, one JSON object per line:
  in  (supervisor -> worker): {"t":"turn","id":..,"text":..}  {"t":"answer","id":..,"yes":bool}
                              {"t":"interrupt"}  {"t":"mode","mode":"ask"|"edits"}  {"t":"shutdown"}
  out (worker -> supervisor): ready, turn_start, progress, approval, approval_done, answer, turn_end, error
Every string that leaves this process goes through gnoc_secrets.redact first.
"""
import json
import os
import secrets
import sys
import threading
import time

APPROVAL_TIMEOUT_S = 300.0          # the gateway's default; an unanswered prompt is a no
MAX_LINE = 1 << 20                  # a command line larger than this is dropped, never parsed
MAX_TEXT = 32_000                   # characters in one message
CAPTURE_KEEP = 4_000_000            # see _install_capture
AUTO_EDIT_TOOLS = frozenset({"edit_file", "write_file"})
MODES = frozenset({"ask", "edits"})


class Pipe:
    """The protocol channel. Writes are serialized: the reader thread and the turn both emit."""

    def __init__(self, fd_in, fd_out):
        self._in = os.fdopen(fd_in, "rb", buffering=0)
        self._out = os.fdopen(fd_out, "wb", buffering=0)
        self._lock = threading.Lock()
        self.redact = lambda s: s

    def emit(self, kind, **fields):
        row = {"t": kind, "ts": round(time.time(), 3)}
        for k, v in fields.items():
            row[k] = self.redact(v) if isinstance(v, str) else v
        data = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            try:
                self._out.write(data)
            except (BrokenPipeError, OSError):
                os._exit(0)   # the supervisor is gone: nobody can approve anything, so stop now

    def lines(self):
        buf = b""
        while True:
            chunk = self._in.read(65536)
            if not chunk:
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if len(line) <= MAX_LINE:
                    yield line
            if len(buf) > MAX_LINE:
                buf = b""     # an over-long line: drop it whole rather than parse a fragment


def _isolate_stdio():
    """Move the protocol off fds 0 and 1 before gnoc is imported. Tools start subprocesses that inherit the
    standard descriptors; one that wrote to fd 1 or read fd 0 would corrupt the protocol or consume a yes that
    was meant for the approval prompt."""
    proto_in, proto_out = os.dup(0), os.dup(1)
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(2, 1)
    os.close(null)
    sys.stdin = open(os.devnull, encoding="utf-8")
    sys.stdout = sys.stderr
    return Pipe(proto_in, proto_out)


def _install_capture(runner):
    """AgentRunner's capture hands on_progress the tail of everything written, cut at 8000 characters, which is
    right for a chat message and wrong here: the GUI shows the whole turn and needs each new piece exactly once.
    With the tail kept long enough, the new piece is the text after what was already sent. Set on the class,
    in this process only, which runs nothing but this one session."""
    runner._Capture.KEEP = CAPTURE_KEEP


def _inside(path, root):
    try:
        p = os.path.realpath(os.path.join(root, path))
    except (TypeError, ValueError):
        return False
    root = os.path.realpath(root)
    return p == root or p.startswith(root + os.sep)


class Session:
    def __init__(self, pipe, G, runner_mod, repo):
        self.pipe = pipe
        self.G = G
        self.repo = repo
        self.mode = "ask"
        self.pending = {}            # approval id -> [threading.Event, answer]
        self.plock = threading.Lock()
        self.busy = threading.Event()
        self.turns = []
        self.cv = threading.Condition()
        self.stop = False

        class _Runner(runner_mod.AgentRunner):
            def _build(inner):
                # Each gnoc code session has its own gnoc state folder, so "last" is this session's own
                # conversation: it carries on where it stopped. With none saved yet it starts a new one.
                try:
                    saved = bool(os.listdir(G.SESSIONS_DIR))
                except OSError:
                    saved = False
                a = G.Agent(interactive=False, resume="last" if saved else None)
                a.ctx.remote_denied = inner.denied
                return a

        self.runner = _Runner(G)
        self.runner.agent = self.runner._build()

    # ------------------------------------------------------------------ approvals
    def approver(self, name, detail):
        name, detail = str(name), str(detail)
        first = detail.strip().splitlines()[0].strip() if detail.strip() else ""
        if self.mode == "edits" and name in AUTO_EDIT_TOOLS and first and _inside(first, self.repo):
            self.pipe.emit("approval_auto", tool=name, detail=detail[:1500])
            return True
        aid = secrets.token_hex(6)
        ev = threading.Event()
        with self.plock:
            self.pending[aid] = [ev, None]
        self.pipe.emit("approval", id=aid, tool=name, detail=detail[:1500])
        ev.wait(APPROVAL_TIMEOUT_S)
        with self.plock:
            answer = self.pending.pop(aid, [None, None])[1]
        yes = answer is True
        self.pipe.emit("approval_done", id=aid, yes=yes, timed_out=answer is None)
        return yes

    def answer(self, aid, yes):
        with self.plock:
            slot = self.pending.get(str(aid))
            if slot is None:
                return
            slot[1] = True if yes is True else False
            slot[0].set()

    def deny_all(self):
        with self.plock:
            for slot in self.pending.values():
                slot[1] = False
                slot[0].set()

    # ------------------------------------------------------------------ turns
    def run_turn(self, tid, text):
        sent = [0]

        def progress(tail):
            new = tail[sent[0]:]
            sent[0] = len(tail)
            if new:
                self.pipe.emit("progress", id=tid, text=new)

        self.busy.set()
        self.pipe.emit("turn_start", id=tid)
        ok = True
        try:
            ready, why = model_ready(self.G)
            if not ready:
                ok = False
                self.pipe.emit("error", id=tid, text=f"gnoc has no working model yet: {why}. "
                                                     "Run  gnoc setup  in a terminal to set one up.")
                return
            self.G.INTERRUPT.clear()
            answer = self.runner.turn(text, typed=text, approver=self.approver, on_progress=progress)
            self.pipe.emit("answer", id=tid, text=str(answer))
        except KeyboardInterrupt:
            ok = False
            self.pipe.emit("answer", id=tid, text="Stopped.")
        except Exception as e:  # noqa: BLE001 - one failed turn must not end the session
            ok = False
            self.pipe.emit("error", id=tid, text=f"{type(e).__name__}: {e}")
        finally:
            self.busy.clear()
            self.pipe.emit("turn_end", id=tid, ok=ok)

    def loop(self):
        while True:
            with self.cv:
                while not self.turns and not self.stop:
                    self.cv.wait()
                if self.stop:
                    return
                tid, text = self.turns.pop(0)
            self.run_turn(tid, text)

    def on_line(self, raw):
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if not isinstance(msg, dict):
            return
        kind = msg.get("t")
        if kind == "turn":
            text = msg.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
                self.pipe.emit("error", id=msg.get("id"), text="That message is empty or too long.")
                return
            with self.cv:
                if self.busy.is_set() or self.turns:
                    self.pipe.emit("error", id=msg.get("id"), text="gnoc is still working on the last message.")
                    return
                self.turns.append((str(msg.get("id") or secrets.token_hex(4)), text))
                self.cv.notify()
        elif kind == "answer":
            self.answer(msg.get("id"), msg.get("yes"))
        elif kind == "interrupt":
            self.G.INTERRUPT.set()
            self.deny_all()
        elif kind == "mode" and msg.get("mode") in MODES:
            self.mode = msg["mode"]
            self.pipe.emit("mode", mode=self.mode)
        elif kind == "shutdown":
            self.G.INTERRUPT.set()
            self.deny_all()
            with self.cv:
                self.stop = True
                self.cv.notify()


def model_ready(G):
    """(True, "") when a configured model can answer now, else (False, why), from gnoc chat's own start-up check: the
    one its terminal runs before the first prompt (gnoc_core.cli._model_ready -> gnoc_setup.usable). That check also
    starts gnoc's engine when this install uses it and nothing is listening, after a reboot or once WSL has stopped.
    The gateway seam gnoc code drives turns through does not run it, so before this a turn on a PC whose engine had
    stopped failed with `URLError: Connection refused` (found on a real Windows PC, 0.1.2). Cheap when the model is up:
    a refused port answers at once and gnoc chat caches its verdict for 30 s. GNOC_NO_SETUP=1 skips it, as it does in
    gnoc chat. A gnoc chat without the check (or one whose check breaks) is treated as ready: the turn then says what
    is wrong itself."""
    if os.environ.get("GNOC_NO_SETUP") == "1":
        return True, ""
    try:
        import gnoc_setup
        ok, why = gnoc_setup.usable(G.role_spec("lead"), G.role_spec("worker"))
    except Exception:  # noqa: BLE001 - see above: never worse than not checking
        return True, ""
    return bool(ok), str(why or "")


def _model_label(G):
    try:
        lead, host = G.resolve("lead", quiet=True)
        short = getattr(G, "_short_model", lambda m: m)(lead)
        return f"{short}@{host}" if host else str(short)
    except Exception:  # noqa: BLE001 - no model is a state the GUI shows, not a crash
        return ""


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="gnoc-code-worker")
    ap.add_argument("--app", required=True, help="gnoc chat's install folder")
    ap.add_argument("--state", required=True, help="this session's own gnoc state folder")
    ap.add_argument("--repo", required=True)
    args = ap.parse_args(argv)

    pipe = _isolate_stdio()
    scripts = os.path.join(args.app, "scripts")
    if not os.path.isdir(scripts):
        pipe.emit("fatal", text=f"gnoc chat is not at {args.app}")
        return 2
    sys.path.insert(0, scripts)
    os.makedirs(args.state, mode=0o700, exist_ok=True)
    try:
        os.chdir(args.repo)
        import gnoc_secrets
        import gnoc_agent as G
        from gnoc_gateway import runner
    except Exception as e:  # noqa: BLE001 - say why, the supervisor shows it
        pipe.emit("fatal", text=f"could not load gnoc chat: {type(e).__name__}: {e}")
        return 2
    pipe.redact = gnoc_secrets.redact
    _install_capture(runner)
    runner.configure(G, args.state)
    G._ACTIVE_ROOT[0] = os.path.realpath(args.repo)
    try:
        sess = Session(pipe, G, runner, os.path.realpath(args.repo))
    except Exception as e:  # noqa: BLE001
        pipe.emit("fatal", text=f"could not start a gnoc session: {type(e).__name__}: {e}")
        return 2
    version = ""
    try:
        with open(os.path.join(args.app, "VERSION"), encoding="utf-8") as fh:
            version = fh.read().strip()[:40]
    except OSError:
        pass
    history = [m for m in (sess.runner.agent.s.get("history") or [])
               if isinstance(m, dict) and m.get("role") in ("user", "assistant")]
    pipe.emit("ready", model=_model_label(G), gnoc_version=version, sid=str(sess.runner.agent.s.get("sid") or ""),
              turns=len([m for m in history if m.get("role") == "user"]))

    t = threading.Thread(target=sess.loop, name="gnoc-code-turns", daemon=True)
    t.start()
    for line in pipe.lines():
        sess.on_line(line)
        if sess.stop:
            break
    sess.G.INTERRUPT.set()
    sess.deny_all()
    with sess.cv:
        sess.stop = True
        sess.cv.notify()
    t.join(timeout=10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
