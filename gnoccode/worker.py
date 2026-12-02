"""One gnoc code session: a gnoc chat agent driven over a JSON-lines pipe.

The supervisor (sessions.py) starts this file with gnoc chat's own Python (its private venv), one process
per session. That is not a convenience: gnoc chat keeps its agent state in process-wide module globals, so two
sessions in one process would share a goal, a repo and an approval hook. The messenger gateway runs one turn at
a time per process for the same reason.

The turn goes through gnoc_gateway.runner.AgentRunner, the same seam the Telegram/Slack/Signal gateway uses, so
every gate gnoc chat has (approval engine, deny rules, scope gate, secret redaction, the plugin add-only check)
runs exactly as it does there. This file adds no gate of its own and removes none; it only carries the user's
yes or no to the remote-approver hook, and a yes reaches the engine only as the literal True.

Slash commands (0.2.0) go through gnoc chat's own handle_slash, the function its terminal calls, after the allow
list in slash.py: the commands that widen what the agent may do without asking are refused here before gnoc chat
sees them, and gnoc chat's typed-line check (agent._typed_line, which this file never sets) refuses them again.
A command runs under the same guard a turn does: auto mode off, the remote approver bound, skip-perms off after.

Protocol, one JSON object per line:
  in  (supervisor -> worker): {"t":"turn","id":..,"text":..}  {"t":"command","id":..,"text":"/..."}
                              {"t":"answer","id":..,"yes":bool}  {"t":"interrupt"}
                              {"t":"mode","mode":"ask"|"edits"}  {"t":"shutdown"}
                              {"t":"models","id":..}  {"t":"gnoc_changes","id":..}
  out (worker -> supervisor): ready, turn_start, progress, stream, approval, approval_done, answer, output, status,
                              turn_end, error, models, gnoc_changes
Every string that leaves this process goes through gnoc_secrets.redact first.
"""
import contextlib
import importlib.util
import json
import os
import re
import secrets
import signal
import sys
import threading
import time

APPROVAL_TIMEOUT_S = 300.0          # the gateway's default; an unanswered prompt is a no
# Characters of an approval question the window is given, and diff rows of an edit. gnoc chat cuts a question to
# the approver's detail_limit and SAYS so in its last line; a phone gets 1500 characters and 12 rows. 0.5.0 left the
# phone's limit in place and then cut again at 1500 itself, which dropped gnoc chat's own "TRUNCATED" line: a command
# padded past 1500 characters reached the window with its tail ("; rm -f ...") gone, and nothing said so.
APPROVAL_SHOW = 20_000
APPROVAL_ROWS = 400
MAX_LINE = 1 << 20                  # a command line larger than this is dropped, never parsed
MAX_TEXT = 32_000                   # characters in one message
CAPTURE_KEEP = 1_000_000            # characters of a command's own output kept for its result
OUTPUT_MAX = 200_000                # characters of one command's output shown in the window
PLAN_STEPS_MAX = 60
STREAM_EVERY_S = 0.08               # the window gets a turn's streamed answer at most this often
STREAM_MAX = 400_000                # characters of one model call streamed; past this the answer waits for the end
USAGE_EVERY_S = 3.0                 # the status bar's token count is refreshed at most this often during a turn
AUTO_EDIT_TOOLS = frozenset({"edit_file", "write_file"})
MODES = frozenset({"ask", "edits"})
# Commands whose result is a model's answer (they run turns): the answer is shown as one, like a message's.
TURN_COMMANDS = frozenset({"work", "deep", "plan", "hunt", "goal"})
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[@-Z\\-_]")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _load_slash():
    """slash.py, loaded by its path: this file runs as a script under -I, so its folder is not on the import path
    (and must not be: gnoc chat has modules of its own named paths and cli)."""
    spec = importlib.util.spec_from_file_location(
        "gnoccode_slash", os.path.join(os.path.dirname(os.path.abspath(__file__)), "slash.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def clean(text):
    """Terminal text as plain text: colour codes and control characters out."""
    return _CTRL.sub("", _ANSI.sub("", str(text or "")))


class Pipe:
    """The protocol channel. Writes are serialized: the reader thread and the turn both emit."""

    def __init__(self, fd_in, fd_out):
        self._in = os.fdopen(fd_in, "rb", buffering=0)
        self._out = os.fdopen(fd_out, "wb", buffering=0)
        self._lock = threading.Lock()
        self.redact = lambda s: s
        self.scrub = ()          # an API key typed into the command that is running: never echoed back

    def _safe(self, v):
        v = self.redact(v)
        for secret in self.scrub:
            v = v.replace(secret, "••••")
        return v

    def emit(self, kind, **fields):
        row = {"t": kind, "ts": round(time.time(), 3)}
        for k, v in fields.items():
            row[k] = self._safe(v) if isinstance(v, str) else v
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
    """AgentRunner's capture hands on_progress the TAIL of everything written (the last 8000 characters), which is
    right for a chat message and wrong here: the window shows the whole turn and needs each new piece exactly once.
    0.1 kept a 4,000,000-character tail and sent what was past the last length it saw, so output beyond that was
    silently dropped (the tail stopped growing) and every write copied the whole tail. This capture hands on the
    new piece itself and keeps only a bounded tail for a command's result. Set on the module, in this process only,
    which runs nothing but this one session."""
    import io

    class _Pieces(io.TextIOBase):
        KEEP = CAPTURE_KEEP

        def __init__(self, on_progress):
            super().__init__()
            self.on_progress = on_progress
            self._parts, self._size = [], 0
            self._lock = threading.Lock()

        def writable(self):
            return True

        @property
        def text(self):
            with self._lock:
                return "".join(self._parts)

        def write(self, s):
            s = str(s)
            if not s:
                return 0
            with self._lock:
                self._parts.append(s)
                self._size += len(s)
                while self._size > self.KEEP and len(self._parts) > 1:
                    self._size -= len(self._parts.pop(0))
            if self.on_progress is not None:
                with contextlib.suppress(Exception):   # a broken progress callback must not break the turn
                    self.on_progress(s)
            return len(s)

        def flush(self):
            return None

    runner._Capture = _Pieces


class Draft:
    """The agent's stream sink (ctx.stream_sink, gnoc chat 2026.12.01.1 and later): the answer as the model writes
    it, for the window to draw while the turn runs. It is only a preview: the turn's real answer still arrives as
    an "answer" event and replaces it, and an older gnoc chat that never calls the sink just shows the answer at the
    end, as before.

    Pieces are batched (one event per STREAM_EVERY_S, not one per token) and pass through gnoc chat's secret
    redaction like everything else, but redaction cannot see a secret that is split across two pieces. So the
    whole text of the model call so far is redacted each time, and the last word, which may be the start of a
    secret, is held back until a space, a newline or the end of the call shows it is complete. None from the agent
    means a new model call: what came before was a tool step's lead-in, and the window starts a fresh draft."""

    def __init__(self, pipe, tid, on_step=None, clock=time.monotonic):
        self.pipe, self.tid, self.on_step, self.clock = pipe, tid, on_step, clock
        # the clock is read only when something is sent, so the first whole word goes out at once
        self.step, self.raw, self.sent, self.last = 0, "", "", float("-inf")
        self.lock = threading.Lock()

    def __call__(self, text):
        if text is None:
            self.flush(final=True)
            with self.lock:
                self.step += 1
                self.raw = self.sent = ""
            if self.on_step is not None:
                with contextlib.suppress(Exception):
                    self.on_step()
            return
        with self.lock:
            if len(self.raw) >= STREAM_MAX:
                return
            self.raw += str(text)
            due = self.clock() - self.last >= STREAM_EVERY_S
        if due:
            self.flush()

    def flush(self, final=False):
        with self.lock:
            if not self.raw:
                return
            safe = self.pipe._safe(clean(self.raw))
            upto = len(safe) if final else max(safe.rfind(" "), safe.rfind("\n"), safe.rfind("\t")) + 1
            part = safe[:upto]
            if part == self.sent:
                return
            self.last = self.clock()
            if part.startswith(self.sent):
                delta, reset = part[len(self.sent):], False
            else:
                delta, reset = part, True     # redaction rewrote text already shown: send the whole draft again
            self.sent = part
            step = self.step
        self.pipe.emit("stream", id=self.tid, step=step, text=delta, **({"reset": True} if reset else {}))


def _sink(agent, fn):
    """Point the agent's stream sink at `fn` (None to stop). An older gnoc chat ignores the attribute; one whose
    context object refuses new attributes just never streams."""
    with contextlib.suppress(Exception):
        agent.ctx.stream_sink = fn


def _watch_tool_args(G, box):
    """Keep the arguments of the tool call that is being asked about, for the approver. gnoc chat hands an
    approver only a display string (the path, a line break, the first rows of the diff, cut at 1500 characters),
    and a decision cannot rest on that: a path can hold a line break of its own, or be long enough that the cut
    lands inside it. gnoc chat's own _approve gets the real arguments, and every caller reaches it through the
    facade, so it is wrapped here, in this process only, to note them for the length of the question."""
    original = G._approve

    def watched(name, args, *rest, **kw):
        box.call = (str(name), dict(args) if isinstance(args, dict) else {})
        try:
            return original(name, args, *rest, **kw)
        finally:
            box.call = None

    G._approve = watched


def _edit_target(G, first, repo):
    """The file an edit_file / write_file request would really touch, when that file is inside the session
    folder; else None. gnoc chat resolves the path its own way (it expands ~, reads 'home/...' and 'tmp/...' as
    absolute paths that lost their slash, and also reaches its workspace and ~/Downloads), so the question is put
    to gnoc chat's own resolver and the answer is then held to this folder. 0.1 joined the text onto the folder
    itself, so '~/Downloads/other-project/x' looked inside the folder while gnoc chat wrote to the other project."""
    if not isinstance(first, str) or not first or len(first) > 4096 or _CTRL.search(first) or "\n" in first \
            or "\r" in first or "\t" in first:
        return None      # no path, or one with a control character in it: ask
    try:
        real = G._inside_ws(first)
    except Exception:  # noqa: BLE001 - no resolver, or it failed: ask
        return None
    if not isinstance(real, str) or not real:
        return None
    real = os.path.realpath(real)
    root = os.path.realpath(repo)
    return real if real == root or real.startswith(root + os.sep) else None


class _Approver:
    """What gnoc chat is handed as the approver: the session's question, and how much of a question and of a diff
    the window has room for (APPROVAL_SHOW, APPROVAL_ROWS), which gnoc chat reads off it as attributes."""
    detail_limit = APPROVAL_SHOW
    preview_rows = APPROVAL_ROWS

    def __init__(self, ask):
        self._ask = ask

    def __call__(self, name, detail):
        return self._ask(name, detail)


class Session:
    def __init__(self, pipe, G, runner_mod, repo, slash=None):
        self.pipe = pipe
        self.G = G
        self.repo = repo
        self.runner_mod = runner_mod
        self.slash = slash
        self.box = threading.local()         # the tool call being asked about, per thread
        self.stopped = False                 # Stop was pressed for the message that is running
        with contextlib.suppress(Exception):   # no _approve to watch: auto-accept then always asks
            _watch_tool_args(G, self.box)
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
    @property
    def approver(self):
        """The approver gnoc chat is handed, carrying the window's limits (see _Approver)."""
        return _Approver(self.ask)

    def ask(self, name, detail):
        name, detail = str(name), str(detail)
        if len(detail) > APPROVAL_SHOW + 400:
            # a backstop for an engine that does not cut to detail_limit: never shorter without saying so
            detail = (detail[:APPROVAL_SHOW] + f"\n[TRUNCATED: {len(detail) - APPROVAL_SHOW} more characters not "
                      "shown. Deny unless you know the whole request.]")
        # Auto-accept edits is decided from the call's real path argument (see _watch_tool_args), never from the
        # text shown. With no noted call (a gnoc chat that does not ask through _approve), it asks.
        call = getattr(self.box, "call", None)
        path = call[1].get("path") if call and call[0] == name else None
        if self.mode == "edits" and name in AUTO_EDIT_TOOLS and _edit_target(self.G, path, self.repo):
            self.pipe.emit("approval_auto", tool=name, detail=detail[:1500])
            return True
        aid = secrets.token_hex(6)
        ev = threading.Event()
        with self.plock:
            self.pending[aid] = [ev, None]
        self.pipe.emit("approval", id=aid, tool=name, detail=detail)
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
    @contextlib.contextmanager
    def guarded(self, typed, tid):
        """What AgentRunner.turn sets before a turn and puts back after it, for the work this file starts itself
        (a slash command, a plan-mode request, a goal picking itself back up). Same rules: never with skip-perms,
        auto mode off before and after, the remote approver bound for exactly this long."""
        G, a = self.G, self.runner.agent
        if G.SKIP_PERMS[0]:
            raise RuntimeError("refused: skip-perms is on in this process, and gnoc code never runs without "
                               "approvals")
        a.s["auto"] = False
        a.ctx.remote_denied = self.runner.denied
        a.ctx.remote_approver = self.approver
        if typed is not None:
            a.s["_typed"] = typed
        cap = self.runner_mod._Capture(self._progress(tid))
        try:
            with contextlib.redirect_stdout(cap), contextlib.redirect_stderr(cap):
                yield cap
        finally:
            a.ctx.remote_approver = None
            a.s["auto"] = False
            G.SKIP_PERMS[0] = False     # nothing a command did may leave it on for the next turn

    def _last_answer(self, since=0):
        hist = self.runner.agent.s.get("history") or []
        for m in reversed(hist[since:] if since <= len(hist) else hist):
            if isinstance(m, dict) and m.get("role") == "assistant" and str(m.get("content") or "").strip():
                return str(m["content"]).strip()
        return ""

    def status(self):
        """What the window shows beside the conversation: the model, how full the context is, the plan. Each
        part is read through gnoc chat and each may be missing in an older release, so each stands alone."""
        G, a = self.G, self.runner.agent
        out = {"model": _model_label(G)}

        def part(key, fn):
            try:
                v = fn()
            except Exception:  # noqa: BLE001 - a missing part is shown as missing, never as a failed turn
                return
            if v is not None:
                out[key] = v

        part("ctx", lambda: max(0, min(100, int(G.prompt_ctx_pct(a)))))
        part("plan_mode", lambda: bool(a.s.get("plan_mode")))
        part("effort", lambda: str(G.EFFORT[0])[:16])
        part("offline", lambda: bool(G.OFFLINE[0]))
        part("chat_mode", lambda: str(a.s.get("mode") or "auto")[:16])
        part("conversation", lambda: str(a.s.get("sid") or "")[:64])
        part("messages", lambda: len([m for m in (a.s.get("history") or [])
                                      if isinstance(m, dict) and m.get("role") == "user"]))

        def usage():
            u = G.MON.session_usage()
            out = {"calls": int(u["calls"]), "in": int(u["in"]), "out": int(u["out"]),
                   "cached": int(u.get("cached") or 0)}
            short = getattr(G.MON, "short_model", lambda m: m)
            rows = []
            for key, v in list(u.get("models") or [])[:8]:
                with contextlib.suppress(Exception):
                    rows.append({"model": str(short(key))[:80], "calls": int(v["calls"]), "in": int(v["in"]),
                                 "out": int(v["out"])})
            out["models"] = rows
            # gnoc chat's /usage reports tokens, not money. A cost is passed on only if a gnoc chat ever reports one.
            if isinstance(u.get("cost"), (int, float)) and not isinstance(u.get("cost"), bool):
                out["cost"] = round(float(u["cost"]), 6)
            return out

        def window():
            lead, host = G.resolve("lead", quiet=True)
            try:
                return int(G.ctx_for(host, lead))
            except TypeError:           # an older ctx_for takes the host only
                return int(G.ctx_for(host))

        def plan():
            import gnoc_plan
            p = gnoc_plan.load(a.s.get("sid"))
            if not p:
                return None
            steps = [{"action": str(st.get("action") or "")[:300], "status": str(st.get("status") or "pending")[:12]}
                     for st in p["steps"][:PLAN_STEPS_MAX] if isinstance(st, dict)]
            return {"goal": str(p.get("goal") or "")[:300], "steps": steps}

        def goal():
            d = G._goal_live(a)      # the goal this conversation is driving, or None
            return (str(d.get("text") or "")[:300] or None) if d else None

        part("usage", usage)
        part("window", window)
        part("plan", plan)
        part("goal", goal)
        return out

    def emit_status(self):
        with contextlib.suppress(Exception):   # the status line is a courtesy: it never fails a turn
            self.pipe.emit("status", **self.status())
        self._usage_at = time.monotonic()

    def usage_tick(self):
        """Between two model calls of one turn: the status bar's token count follows the turn, not just its end."""
        if time.monotonic() - getattr(self, "_usage_at", 0.0) >= USAGE_EVERY_S:
            self.emit_status()

    def draft(self, tid):
        d = Draft(self.pipe, tid, on_step=self.usage_tick)
        _sink(self.runner.agent, d)
        return d

    def gnoc_changes(self):
        """gnoc chat's own record of the files it wrote in this conversation (what /changes shows), as rows."""
        rows = []
        for item in list(self.G.changes(self.runner.agent.ctx) or [])[:500]:
            try:
                rel, state, (_rows, adds, dels) = item
            except (TypeError, ValueError):
                continue
            rows.append({"path": str(rel), "state": str(state)[:12], "adds": int(adds), "dels": int(dels)})
        return rows

    def model_catalog(self):
        """The models the window can choose, read through gnoc chat's own catalogue.

        `model_rows()` asks every configured model server for `/api/tags` (a few seconds when a host is
        down), so the caller runs this off the turn thread. Cloud providers are listed too: gnoc chat's
        /model already accepts one, and a GUI picker that hid them would be a second-class citizen.
        Read-only: choosing a model is still the `/model` command, with gnoc chat's own validation."""
        G = self.G
        try:
            current = _model_label(G)
        except Exception:  # noqa: BLE001 - an unreadable role shows as "no current model"
            current = ""
        rows = []
        try:
            raw = G.model_rows()
        except Exception:  # noqa: BLE001 - a missing catalogue is an empty picker, never a failed request
            raw = []
        for row in raw or []:
            try:
                host, name, size = row
            except (TypeError, ValueError):
                continue
            rows.append({"host": str(host), "name": str(name), "size": int(size or 0), "cloud": False})
        try:
            for row in G._cloud_model_rows() or []:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    rows.append({"host": str(row[0]), "name": str(row[1]), "size": 0, "cloud": True})
        except Exception:  # noqa: BLE001, S110 - an older gnoc chat has no cloud catalogue
            pass
        try:
            missing = [str(x) for x in (G.MODEL_ROWS_MISSING or [])]
        except Exception:  # noqa: BLE001
            missing = []
        current_name, sep, current_host = current.rpartition("@")
        if not sep:                         # a label with no host is the bare model name
            current_name, current_host = current, ""
        short = getattr(G, "_short_model", lambda m: m)
        for row in rows:
            try:
                shown = str(short(row["name"]))   # the label drops a tag: qwen3:8b reads qwen3
            except Exception:  # noqa: BLE001
                shown = row["name"]
            row["current"] = bool(current_name) and shown == current_name and \
                (not current_host or row["host"] == current_host)
        return {"rows": rows, "current": current, "missing": missing}

    def _progress(self, tid):
        def progress(piece):
            # /work, /plan go and a live goal run turn after turn, and gnoc chat clears its Stop flag at the start
            # of each: a Stop that lands between two turns would be forgotten. This side remembers it and raises
            # the flag again whenever the stopped work prints anything.
            if self.stopped and not self.G.INTERRUPT.is_set():
                self.G.INTERRUPT.set()
            if piece:
                self.pipe.emit("progress", id=tid, text=piece)
        return progress

    def run_turn(self, tid, text):
        G, a = self.G, self.runner.agent
        self.busy.set()
        self.pipe.emit("turn_start", id=tid)
        ok = True
        try:
            # (the Stop flag was cleared when this message was accepted, see on_line: a Stop pressed while the
            # model check below starts the engine must still stop the turn. 0.1 cleared it after the check.)
            ready, why = model_ready(G)
            if G.INTERRUPT.is_set():
                ok = False
                self.pipe.emit("answer", id=tid, text="Stopped.")
                return
            if not ready:
                ok = False
                self.pipe.emit("error", id=tid, text=f"gnoc has no working model yet: {why}. "
                                                     "Run  gnoc setup  in a terminal to set one up.")
                return
            a.interrupted = False
            draft = self.draft(tid)
            # An @path in the person's own message attaches that file, as it does in the terminal. gnoc chat's own
            # function does it, with its own rules (never a secrets file). The typed words stay the original.
            sent = text
            try:
                sent = G.expand_mentions(text) or text
            except Exception:  # noqa: BLE001 - a gnoc chat without it: the mention stays plain text
                sent = text
            if a.s.get("plan_mode"):
                # Plan mode: the lead proposes a plan and stops; nothing is implemented until the person says so.
                before = len(a.s.get("history") or [])
                with self.guarded(text, tid):
                    G._plan_request(a, sent)
                answer = self._last_answer(before) or "No plan was proposed."
            else:
                answer = self.runner.turn(sent, typed=text, approver=self.approver,
                                          on_progress=self._progress(tid))
                # the answer to the person's own message first; what a live goal then does is shown after it.
                # The draft is flushed first, so no streamed piece can arrive after the answer that replaces it.
                draft.flush(final=True)
                self.pipe.emit("answer", id=tid, text=str(answer))
                before = len(a.s.get("history") or [])
                self.follow_goal(text, tid)
                answer = self._last_answer(before)
                if not answer:
                    return
            draft.flush(final=True)
            self.pipe.emit("answer", id=tid, text=str(answer))
        except KeyboardInterrupt:
            ok = False
            self.pipe.emit("answer", id=tid, text="Stopped.")
        except Exception as e:  # noqa: BLE001 - one failed turn must not end the session
            ok = False
            self.pipe.emit("error", id=tid, text=f"{type(e).__name__}: {e}")
        finally:
            _sink(a, None)
            self.busy.clear()
            self.emit_status()
            self.pipe.emit("turn_end", id=tid, ok=ok)

    def follow_goal(self, text, tid):
        """A live /goal picks itself back up after the person's message, as it does at gnoc chat's prompt. Only when
        this gnoc chat has the function and a goal is live; every action still asks."""
        G, a = self.G, self.runner.agent
        try:
            live = bool(G._goal_live(a))
        except Exception:  # noqa: BLE001
            return
        if not live or G.INTERRUPT.is_set() or self.stopped:
            return
        with self.guarded(None, tid):
            G.goal_after_turn(a, text)

    def custom_commands(self):
        """The person's own command files, less every name gnoc chat answers itself. gnoc chat tries its own
        commands before a command file, and a repo can hold a file named after one (<repo>/.gnoc/commands/
        collab.md): that name would pass as "a command file" and run the built-in command instead. If gnoc
        chat's own list cannot be read, no command file runs."""
        try:
            import gnoc_hooks
            from gnoc_core.commands import builtin_command_names
            return set(gnoc_hooks.commands(self.G.root())) - set(builtin_command_names({}))
        except Exception:  # noqa: BLE001
            return set()

    def run_command(self, tid, line):
        """One slash command, through the allow list and then gnoc chat's own handle_slash."""
        G, a, slash = self.G, self.runner.agent, self.slash
        self.busy.set()
        shown = slash.mask(line)
        # the key itself (and nothing shorter than a key could be) is replaced in everything sent back
        self.pipe.scrub = tuple(w for w in line.split() if len(w) >= 8 and w not in shown.split())
        self.pipe.emit("turn_start", id=tid, cmd=shown)
        ok = True
        try:
            try:
                cmd, _rest, run = slash.check(line, custom=self.custom_commands())
            except slash.Refused as e:
                ok = False
                self.pipe.emit("error", id=tid, text=str(e))
                return
            if cmd == "help":
                self.pipe.emit("output", id=tid, text=slash.help_text())
                return
            if G.INTERRUPT.is_set():
                ok = False
                self.pipe.emit("output", id=tid, text="Stopped.")
                return
            a.interrupted = False
            before = len(a.s.get("history") or [])
            sid = a.s.get("sid")
            draft = self.draft(tid)
            with self.guarded(None, tid) as cap:
                G.handle_slash(a, run, {})
            draft.flush(final=True)
            text = clean(cap.text).strip()
            hist = a.s.get("history") or []
            answered = (a.s.get("sid") == sid and len(hist) > before
                        and (cmd in TURN_COMMANDS or cmd not in slash.WINDOW))
            if answered and self._last_answer(before):
                self.pipe.emit("answer", id=tid, text=self._last_answer(before))
            else:
                if len(text) > OUTPUT_MAX:
                    text = text[:OUTPUT_MAX] + f"\n... ({len(text) - OUTPUT_MAX} more characters not shown)"
                self.pipe.emit("output", id=tid, text=text or f"{shown}: done.")
        except KeyboardInterrupt:
            ok = False
            self.pipe.emit("output", id=tid, text="Stopped.")
        except Exception as e:  # noqa: BLE001 - one failed command must not end the session
            ok = False
            self.pipe.emit("error", id=tid, text=f"{type(e).__name__}: {e}")
        finally:
            _sink(a, None)
            self.busy.clear()
            self.emit_status()
            self.pipe.emit("turn_end", id=tid, ok=ok)
            self.pipe.scrub = ()

    def loop(self):
        while True:
            with self.cv:
                while not self.turns and not self.stop:
                    self.cv.wait()
                if self.stop:
                    return
                tid, text, kind = self.turns.pop(0)
            if kind == "command":
                self.run_command(tid, text)
            else:
                self.run_turn(tid, text)

    def on_line(self, raw):
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if not isinstance(msg, dict):
            return
        kind = msg.get("t")
        if kind in ("turn", "command"):
            text = msg.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
                self.pipe.emit("error", id=msg.get("id"), text="That message is empty or too long.")
                return
            if kind == "command" and self.slash is None:
                self.pipe.emit("error", id=msg.get("id"), text="Commands are not available in this session.")
                return
            with self.cv:
                if self.busy.is_set() or self.turns:
                    self.pipe.emit("error", id=msg.get("id"), text="gnoc is still working on the last message.")
                    return
                # A new message starts with the Stop flag down. It is cleared here, when the message is accepted,
                # not when its turn begins: a Stop that arrives after this line is for this message.
                self.G.INTERRUPT.clear()
                self.stopped = False
                self.turns.append((str(msg.get("id") or secrets.token_hex(4)), text, kind))
                self.cv.notify()
        elif kind == "models":
            def catalog():
                try:
                    got = self.model_catalog()
                except Exception as e:  # noqa: BLE001 - the picker says why, it never kills the worker
                    self.pipe.emit("models", id=msg.get("id"), error=f"{type(e).__name__}: {e}")
                    return
                self.pipe.emit("models", id=msg.get("id"), **got)
            threading.Thread(target=catalog, daemon=True, name="gnoc-code-models").start()
        elif kind == "gnoc_changes":
            def changed():
                try:
                    rows = self.gnoc_changes()
                except Exception as e:  # noqa: BLE001 - the panel goes without the marks, the worker stays
                    self.pipe.emit("gnoc_changes", id=msg.get("id"), error=f"{type(e).__name__}: {e}")
                    return
                self.pipe.emit("gnoc_changes", id=msg.get("id"), rows=rows)
            threading.Thread(target=changed, daemon=True, name="gnoc-code-changes").start()
        elif kind == "answer":
            self.answer(msg.get("id"), msg.get("yes"))
        elif kind == "interrupt":
            self.stopped = True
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


def _keep_orphans():
    """Linux: make this worker the "subreaper" of everything its tools start (prctl PR_SET_CHILD_SUBREAPER). gnoc
    chat runs a shell command in a session of its own, so `server &` leaves the worker's process group, and once the
    shell exits the server's parent would be init: signalling the group then missed it, and a dev server outlived
    the session, the server and the app (found in the 0.5.0 readiness pass). As a subreaper the worker stays its
    parent, so end_descendants() finds it. Where prctl is not there, nothing changes."""
    with contextlib.suppress(Exception):
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)


def descendants(root, proc="/proc"):
    """Every live process below `root` in the process tree, by parent pid, deepest last. Zombies are left out: they
    have already ended."""
    kids = {}
    try:
        names = os.listdir(proc)
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(os.path.join(proc, name, "stat"), encoding="ascii", errors="replace") as fh:
                rest = fh.read().rsplit(")", 1)[1].split()
            if rest[0] != "Z":
                kids.setdefault(int(rest[1]), []).append(int(name))
        except (OSError, IndexError, ValueError):
            continue
    out, todo = [], [root]
    while todo:
        for child in kids.get(todo.pop(), []):
            out.append(child)
            todo.append(child)
    return out


def end_descendants(grace=3.0):
    """End everything this worker's tools left running: TERM, a moment, then KILL. Run as the worker exits."""
    me = os.getpid()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        left = descendants(me)
        if not left:
            return
        for pid in left:
            with contextlib.suppress(OSError):
                os.kill(pid, sig)
        deadline = time.time() + (grace if sig == signal.SIGTERM else 0)
        while time.time() < deadline and descendants(me):
            with contextlib.suppress(ChildProcessError, OSError):
                while os.waitpid(-1, os.WNOHANG)[0]:     # the worker's own children are reaped as they end
                    pass
            time.sleep(0.05)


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
    _keep_orphans()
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
        sess = Session(pipe, G, runner, os.path.realpath(args.repo), slash=_load_slash())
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
    sess.emit_status()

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
    end_descendants()
    return 0


if __name__ == "__main__":
    sys.exit(main())
