"""The supervisor: one worker process per open session, and each session's event log.

A worker is started the first time a session is used and stopped when it has been idle for WORKER_IDLE_S, when
the session is archived, or when gnoc code exits. Everything it started goes with it: it runs in its own
process group and the whole group is signalled, which is what ends a dev server or a test watcher a tool left
running in the background.
"""
import json
import os
import re
import secrets
import signal
import subprocess
import threading
import time

from . import paths

WORKER_IDLE_S = 30 * 60
EVENTS_KEEP = 20_000          # events kept in memory per session; the log on disk keeps everything
LOG_MAX_BYTES = 64 << 20      # one session's event log; past this the oldest half is dropped
TITLE_MAX = 80
ID_RE = re.compile(r"^[0-9a-f]{16}$")
SYSTEM_ROOTS = ("/", "/etc", "/usr", "/var", "/opt", "/proc", "/sys", "/dev", "/root", "/boot", "/bin",
                "/sbin", "/lib", "/lib64", "/run", "/srv", "/tmp")


class SessionError(Exception):
    pass


class NotFoundError(SessionError):
    pass


class MissingFolder(SessionError):
    """A full path that is not there yet. The window offers to create it (create=True)."""

    def __init__(self, path):
        super().__init__("That folder does not exist yet.")
        self.path = path


# A new folder's name: printable, and nothing Windows cannot hold (a project in the Windows Downloads folder lives on
# an NTFS drive), not "." or "..", and no trailing dot or space (Windows drops them, so the name would change).
NAME_BAD = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
NAME_MAX = 100
NEW_LEVELS_MAX = 4        # folders one request may create below the deepest one that exists
DEFAULT_NAME = "gnoc-%Y-%m-%d-%H%M"


def _system(real):
    """/, /home, the OS trees, /mnt and a whole drive under it (/mnt/c): never a project folder. gnoc chat refuses /,
    /home and the OS trees as well."""
    return (real in SYSTEM_ROOTS or real in ("/home", "/mnt") or bool(re.fullmatch(r"/mnt/[^/]+", real))
            or any(real.startswith(r + "/") for r in SYSTEM_ROOTS if r not in ("/", "/tmp")))


def check_repo(path):
    """A folder a session may work in: an existing directory, given as an absolute path, that is not a system
    folder. gnoc chat applies its own launch-folder rules on top of this inside the worker."""
    if not isinstance(path, str) or not path.strip() or len(path) > 4096 or "\x00" in path:
        raise SessionError("Give the folder as a full path.")
    p = os.path.expanduser(path.strip())
    if not os.path.isabs(p):
        raise SessionError("Give the folder as a full path, starting with / or ~.")
    real = os.path.realpath(p)
    if not os.path.isdir(real):
        raise SessionError("That folder does not exist.")
    if _system(real):
        raise SessionError("gnoc code does not open system folders. Pick a project folder.")
    return real


def check_name(name):
    if not name or len(name) > NAME_MAX or name in (".", "..") or NAME_BAD.search(name) or name[-1] in ". ":
        raise SessionError('A folder name cannot use < > : " / \\ | ? * or control characters, cannot be . or .., '
                           f'cannot end with a dot or a space, and has at most {NAME_MAX} characters.')
    return name


def _new_folder(target):
    """Where creating `target` would put it, checked and not yet made: below the REAL path of the deepest folder that
    exists (so a symlink cannot steer it into a system folder), at most NEW_LEVELS_MAX new folders, each with a name
    Windows can hold, and never in a system folder."""
    target = os.path.normpath(target)
    existing, missing = target, []
    while not os.path.lexists(existing):
        missing.append(os.path.basename(existing))
        existing = os.path.dirname(existing)
        if len(missing) > NEW_LEVELS_MAX:
            raise SessionError(f"That would create more than {NEW_LEVELS_MAX} new folders. Create the parent first.")
    if not os.path.isdir(existing):
        raise SessionError(f"{existing} is a file, not a folder.")
    for name in missing:
        check_name(name)
    final = os.path.join(os.path.realpath(existing), *reversed(missing))
    if _system(final):
        raise SessionError("gnoc code does not create folders in system folders. Pick a project folder.")
    return final


def plan_folder(text, downloads=paths.downloads_dir):
    """What the New session box asks for, without touching the disk: (folder, action), action being
    - "open": it is there;
    - "make": a name (no slash) or an empty box, made in Downloads (an empty box: gnoc-2026-11-29-1530);
    - "ask": a full path (/..., ~/..., or C:\\... on WSL) that is not there, made only after the person says yes.
    Anything that cannot be used raises SessionError. The window shows this as the person types."""
    if text is not None and not isinstance(text, str):
        raise SessionError("Give the folder as a full path.")
    t = (text or "").strip()
    if len(t) > 4096 or "\x00" in t:
        raise SessionError("Give the folder as a full path.")
    win = paths.windows_to_wsl(t) if paths.on_wsl() else None
    if win:
        t = win
    if not t or ("/" not in t and "\\" not in t and not t.startswith("~")):
        base = downloads()
        if not t:
            stem, n = time.strftime(DEFAULT_NAME), 1
            t = stem
            while os.path.lexists(os.path.join(base, t)):
                n += 1
                t = f"{stem}-{n}"
        target = os.path.join(base, check_name(t))
        if os.path.isdir(target):
            return check_repo(target), "open"
        return _new_folder(target), "make"
    p = os.path.expanduser(t)
    if not os.path.isabs(p):
        raise SessionError("Give a folder name, or a full path starting with / or ~.")
    if os.path.isdir(p):
        return check_repo(p), "open"
    if os.path.lexists(p):
        raise SessionError("That is a file, not a folder.")
    return _new_folder(p), "ask"


def resolve_folder(text, create=False, downloads=paths.downloads_dir):
    """The folder for a new session, as (real path, created). A full path that is not there raises MissingFolder
    unless create=True: the person saw the path and said yes."""
    folder, action = plan_folder(text, downloads)
    if action == "open":
        return folder, False
    if action == "ask" and not create:
        raise MissingFolder(folder)
    try:
        os.makedirs(folder, mode=0o755, exist_ok=True)
    except OSError as e:
        raise SessionError(f"Could not create {folder}: {e.strerror or e}.") from None
    return check_repo(folder), True


# ------------------------------------------------------------------ the folder picker
BROWSE_MAX = 500            # folders listed at once; a folder holding more says so
GIT_CHECK_MAX = 200         # rows checked for a .git (each is a stat, slow on a Windows drive)


def _drive(real):
    """('C:', '/mnt/c', rest) for a folder on a mounted Windows drive under WSL, else None."""
    m = re.fullmatch(r"(/mnt/([a-z]))(/.*)?", real)
    return (f"{m.group(2).upper()}:", m.group(1), m.group(3) or "") if m and paths.on_wsl() else None


def _crumbs(real):
    """The path as clickable pieces: C: > Users > you > Downloads on a Windows drive, / > home > you elsewhere."""
    d = _drive(real)
    head, rest = ([{"name": d[0], "path": d[1]}], d[2]) if d else ([{"name": "/", "path": "/"}], real)
    at = head[0]["path"]
    for part in [x for x in rest.split("/") if x]:
        at = os.path.join(at, part)
        head.append({"name": part, "path": at})
    return head


def places():
    """One-click places for the picker: Downloads first, then (on Windows) Desktop and Documents, then home."""
    out = []

    def add(name, p):
        if p and os.path.isdir(p):
            real = os.path.realpath(p)
            if real not in [x["path"] for x in out]:
                out.append({"name": name, "path": real})

    dl = paths.downloads_dir()
    add("Downloads", dl)
    m = re.match(r"(/mnt/[a-z]/Users/[^/]+)/", dl + "/") if paths.on_wsl() else None
    if m:
        prof = m.group(1)
        for name in ("Desktop", "Documents"):
            add(name, next((c for c in (os.path.join(prof, name), os.path.join(prof, "OneDrive", name))
                            if os.path.isdir(c)), None))
        add("Windows home", prof)
    add("Home", os.path.expanduser("~"))
    return out


def browse(text):
    """One folder's subfolders, for the window's folder picker. Read only, and folder names only: files are never
    listed. Hidden folders (.git, .cache) are left out. Any folder you can read can be looked into; only folders
    that are not system folders can be picked (selectable)."""
    if text is not None and not isinstance(text, str):
        raise SessionError("Give the folder as a full path.")
    t = (text or "").strip()
    if len(t) > 4096 or "\x00" in t:
        raise SessionError("Give the folder as a full path.")
    if not t:
        t = paths.downloads_dir()
    win = paths.windows_to_wsl(t) if paths.on_wsl() else None
    p = os.path.expanduser(win or t)
    if not os.path.isabs(p):
        raise SessionError("Give the folder as a full path.")
    real = os.path.realpath(p)
    if not os.path.isdir(real):
        raise SessionError("That folder does not exist.")
    names = []
    try:
        with os.scandir(real) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                try:
                    if e.is_dir():
                        names.append(e.name)
                except OSError:
                    continue
    except PermissionError:
        raise SessionError("gnoc code cannot read that folder.") from None
    except OSError as e:
        raise SessionError(f"Could not read that folder: {e.strerror or e}.") from None
    names.sort(key=str.casefold)
    more = len(names) > BROWSE_MAX
    names = names[:BROWSE_MAX]
    dirs = [{"name": n, "git": i < GIT_CHECK_MAX and os.path.lexists(os.path.join(real, n, ".git"))}
            for i, n in enumerate(names)]
    return {"path": real, "parent": os.path.dirname(real) if real != "/" else None, "crumbs": _crumbs(real),
            "dirs": dirs, "more": more, "selectable": not _system(real),
            "git": os.path.lexists(os.path.join(real, ".git"))}


def clean_title(text):
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return (t[: TITLE_MAX - 1] + "…") if len(t) > TITLE_MAX else t


class Session:
    def __init__(self, sup, meta):
        self.sup = sup
        self.id = meta["id"]
        self.meta = meta
        self.events = []
        self.seq = 0
        self.cv = threading.Condition()
        self.proc = None
        self.lock = threading.Lock()
        self.last_used = time.time()
        self.status = "idle"
        self.pending = {}       # approval id -> event
        self.model = meta.get("model", "")
        self._load_events()

    # ------------------------------------------------------------------ the event log
    @property
    def dir(self):
        return os.path.join(paths.sessions_dir(), self.id)

    @property
    def log_path(self):
        return os.path.join(self.dir, "events.jsonl")

    def _load_events(self):
        try:
            with open(self.log_path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(ev, dict) and isinstance(ev.get("seq"), int):
                        self.events.append(ev)
                        self.seq = max(self.seq, ev["seq"])
        except OSError:
            pass
        self.events = self.events[-EVENTS_KEEP:]
        # A turn or an approval that was open when gnoc code last stopped is not open now.
        open_turn = None
        for ev in self.events:
            if ev.get("t") == "turn_start":
                open_turn = ev.get("id")
            elif ev.get("t") == "turn_end":
                open_turn = None
        if open_turn:
            self._append({"t": "turn_end", "id": open_turn, "ok": False, "note": "gnoc code stopped during this turn"})

    def _append(self, ev):
        with self.cv:
            self.seq += 1
            ev = dict(ev, seq=self.seq)
            self.events.append(ev)
            if len(self.events) > EVENTS_KEEP:
                del self.events[: len(self.events) - EVENTS_KEEP]
            self.cv.notify_all()
        try:
            paths.ensure(self.dir)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
            if os.path.getsize(self.log_path) > LOG_MAX_BYTES:
                self._trim_log()
        except OSError:
            pass
        return ev

    def _trim_log(self):
        with open(self.log_path, encoding="utf-8") as fh:
            lines = fh.readlines()
        tmp = self.log_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(lines[len(lines) // 2:])
        os.replace(tmp, self.log_path)

    def wait_events(self, after, timeout):
        with self.cv:
            if self.seq <= after:
                self.cv.wait(timeout)
            return [e for e in self.events if e["seq"] > after]

    # ------------------------------------------------------------------ the worker
    def _start(self):
        app, python = self.sup.engine()
        state = paths.ensure(os.path.join(self.dir, "gnoc-state"))
        env = dict(os.environ)
        env.setdefault("GNOC_WORKSPACE", os.path.join(os.path.expanduser("~"), ".gnoc"))
        env["GNOC_WS"] = env["GNOC_WORKSPACE"]
        env.setdefault("GNOC_ALLOW_STOCK", "1")
        env["GNOC_NO_UPDATE_CHECK"] = "1"     # the update question belongs in a terminal, not in a worker
        env["PYTHONUNBUFFERED"] = "1"
        env["PATH"] = os.path.dirname(python) + os.pathsep + env.get("PATH", "")
        env.pop("PYTHONPATH", None)
        log = open(os.path.join(paths.ensure(paths.log_dir()), f"worker-{self.id}.log"), "ab")
        try:
            # -I: the session folder is the worker's working directory and is untrusted; isolated mode keeps it,
            # PYTHONPATH and user site-packages off the import path. gnoc chat's own venv packages stay on it.
            self.proc = subprocess.Popen(
                [python, "-I", os.path.join(paths.APP_DIR, "gnoccode", "worker.py"),
                 "--app", app, "--state", state, "--repo", self.meta["repo"]],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, cwd=self.meta["repo"], env=env,
                start_new_session=True, close_fds=True)
        finally:
            log.close()
        self.status = "starting"
        threading.Thread(target=self._read, args=(self.proc,), name=f"gnoc-code-read-{self.id}", daemon=True).start()
        if self.meta.get("mode", "ask") != "ask":
            self._send({"t": "mode", "mode": self.meta["mode"]})

    def ensure_worker(self):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            self.last_used = time.time()

    def _send(self, msg):
        p = self.proc
        if p is None or p.poll() is not None or p.stdin is None:
            raise SessionError("This session's worker is not running.")
        try:
            p.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
            p.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise SessionError("This session's worker stopped.") from e

    def _read(self, proc):
        out = proc.stdout
        for raw in iter(lambda: out.readline(1 << 22), b""):
            try:
                ev = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(ev, dict) or not isinstance(ev.get("t"), str):
                continue
            self._on_worker_event(ev)
        proc.wait()
        if self.proc is proc:
            self.pending.clear()
            self.status = "stopped" if self.status != "error" else "error"
            self._append({"t": "worker_exit", "code": proc.returncode})
            self.sup.touch(self)

    def _on_worker_event(self, ev):
        kind = ev["t"]
        if kind == "ready":
            self.status = "idle"
            self.model = str(ev.get("model") or "")
            self.meta["model"] = self.model
            self.sup.save_index()
        elif kind == "turn_start":
            self.status = "working"
        elif kind == "approval":
            self.pending[str(ev.get("id"))] = ev
            self.status = "waiting"
        elif kind == "approval_done":
            self.pending.pop(str(ev.get("id")), None)
            self.status = "waiting" if self.pending else "working"
        elif kind == "turn_end":
            self.pending.clear()
            self.status = "idle"
        elif kind == "fatal":
            self.status = "error"
        elif kind == "progress":
            self._append(ev)
            return
        self._append(ev)
        self.sup.touch(self)

    # ------------------------------------------------------------------ actions
    def message(self, text):
        if not isinstance(text, str) or not text.strip():
            raise SessionError("Type a message first.")
        if len(text) > 32_000:
            raise SessionError("That message is too long (32,000 characters at most).")
        if text.lstrip().startswith("/"):
            # A slash command acts on a line typed at gnoc chat's own keyboard (/file, /skills review,
            # /permissions, /schedule): typed-only by design. Until gnoc chat can tell a line typed in this
            # window from text a model produced, they stay in the terminal, as they do over the gateway.
            raise SessionError("Slash commands run in the terminal for now: open gnoc chat and type it there.")
        if self.status in ("working", "waiting"):
            raise SessionError("gnoc is still working on the last message. Stop it or wait.")
        self.ensure_worker()
        tid = secrets.token_hex(6)
        self._append({"t": "user", "id": tid, "text": text})
        if not self.meta.get("title_set"):
            self.meta["title"] = clean_title(text) or "New session"
            self.meta["title_set"] = True
        self._send({"t": "turn", "id": tid, "text": text})
        self.status = "working"
        self.sup.touch(self)
        return tid

    def approve(self, aid, yes):
        aid = str(aid)
        if aid not in self.pending:
            raise SessionError("That question is no longer open.")
        self._send({"t": "answer", "id": aid, "yes": yes is True})

    def interrupt(self):
        if self.proc is not None and self.proc.poll() is None:
            self._send({"t": "interrupt"})

    def set_mode(self, mode):
        if mode not in ("ask", "edits"):
            raise SessionError("Unknown mode.")
        self.meta["mode"] = mode
        if self.proc is not None and self.proc.poll() is None:
            self._send({"t": "mode", "mode": mode})
        self._append({"t": "mode", "mode": mode})
        self.sup.touch(self)

    def stop_worker(self, grace=5.0):
        p = self.proc
        if p is None or p.poll() is not None:
            return
        try:
            self._send({"t": "shutdown"})
        except SessionError:
            pass
        try:
            p.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if p.poll() is not None:
                break
            try:
                os.killpg(p.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                p.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                continue
        # the worker is gone; anything it left in its group goes too
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def public(self):
        return {"id": self.id, "title": self.meta.get("title") or "New session", "repo": self.meta["repo"],
                "created": self.meta.get("created"), "updated": self.meta.get("updated"),
                "status": self.status, "mode": self.meta.get("mode", "ask"), "model": self.model,
                "pending": list(self.pending.values())}


class Supervisor:
    def __init__(self, engine):
        self._engine = engine     # () -> (gnoc chat app dir, its venv python)
        self.sessions = {}
        self.lock = threading.RLock()
        self._load_index()
        threading.Thread(target=self._reaper, name="gnoc-code-reaper", daemon=True).start()

    def engine(self):
        return self._engine()

    def _index_path(self):
        return os.path.join(paths.sessions_dir(), "index.json")

    def _load_index(self):
        data = paths.read_json(self._index_path(), {}) or {}
        for meta in data.get("sessions", []) if isinstance(data, dict) else []:
            if not isinstance(meta, dict) or not ID_RE.match(str(meta.get("id", ""))):
                continue
            if meta.get("archived") or not isinstance(meta.get("repo"), str):
                continue
            self.sessions[meta["id"]] = Session(self, meta)

    def save_index(self):
        with self.lock:
            rows = [s.meta for s in self.sessions.values()]
        old = paths.read_json(self._index_path(), {}) or {}
        archived = [m for m in old.get("sessions", []) if isinstance(m, dict) and m.get("archived")]
        paths.write_json_private(self._index_path(), {"v": 1, "sessions": rows + archived[-500:]})

    def touch(self, sess):
        sess.meta["updated"] = round(time.time(), 3)
        self.save_index()

    def create(self, repo, create_folder=False):
        real, made = resolve_folder(repo, create_folder)
        sid = secrets.token_hex(8)
        now = round(time.time(), 3)
        meta = {"id": sid, "repo": real, "title": "New session", "created": now, "updated": now, "mode": "ask"}
        with self.lock:
            sess = Session(self, meta)
            self.sessions[sid] = sess
        paths.ensure(sess.dir)
        self.save_index()
        sess.folder_created = made
        return sess

    def get(self, sid):
        with self.lock:
            sess = self.sessions.get(str(sid))
        if sess is None:
            raise NotFoundError("No such session.")
        return sess

    def archive(self, sid):
        sess = self.get(sid)
        sess.stop_worker()
        with self.lock:
            self.sessions.pop(sess.id, None)
        sess.meta["archived"] = True
        old = paths.read_json(self._index_path(), {}) or {}
        rows = [s.meta for s in self.sessions.values()]
        archived = [m for m in old.get("sessions", []) if isinstance(m, dict) and m.get("archived")]
        paths.write_json_private(self._index_path(), {"v": 1, "sessions": rows + archived[-499:] + [sess.meta]})

    def listing(self):
        with self.lock:
            rows = [s.public() for s in self.sessions.values()]
        return sorted(rows, key=lambda r: r.get("updated") or 0, reverse=True)

    def busy(self):
        with self.lock:
            return any(s.status in ("working", "waiting", "starting") for s in self.sessions.values())

    def _reaper(self):
        while True:
            time.sleep(60)
            now = time.time()
            with self.lock:
                idle = [s for s in self.sessions.values()
                        if s.proc is not None and s.proc.poll() is None and s.status == "idle"
                        and now - s.last_used > WORKER_IDLE_S]
            for s in idle:
                s.stop_worker()

    def shutdown(self):
        with self.lock:
            sessions = list(self.sessions.values())
        for s in sessions:
            s.stop_worker(grace=3.0)
