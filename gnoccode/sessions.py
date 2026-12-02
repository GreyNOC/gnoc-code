"""The supervisor: one worker process per open session, and each session's event log.

A worker is started the first time a session is used and stopped when it has been idle for WORKER_IDLE_S, when
the session is archived, or when gnoc code exits. Everything it started goes with it: it runs in its own
process group and the whole group is signalled, and it is the subreaper of what its tools start, so a dev server
or a test watcher a tool's shell left running in a session of its own is ended too (worker.end_descendants, and
_end_tree here as the backstop).
"""
import json
import os
import re
import secrets
import signal
import subprocess
import threading
import time

from . import gitsafe, paths, slash

WORKER_IDLE_S = 30 * 60
WORKER_START_S = 180          # a worker that has not said "ready" by then is stopped: it never will
EVENTS_KEEP = 20_000          # events kept in memory per session; the log on disk keeps everything
LOG_MAX_BYTES = 64 << 20      # one session's event log; past this the oldest half is dropped
TITLE_MAX = 80
IMPORT_MAX_BYTES = 32 << 20   # one imported file
ID_RE = re.compile(r"^[0-9a-f]{16}$")
SEARCH_MAX = 200              # characters in a search
SEARCH_KINDS = ("user", "answer", "output")
# Questions the supervisor asks a worker off its turn thread; the answer goes to the waiting request, never into the
# transcript. models: the picker's catalogue. gnoc_changes: the files gnoc chat itself wrote in this conversation.
WORKER_REQUESTS = ("models", "gnoc_changes")
STATUS_KEYS = ("model", "ctx", "plan_mode", "effort", "offline", "chat_mode", "conversation", "messages", "usage",
               "plan", "goal")
SYSTEM_ROOTS = ("/", "/etc", "/usr", "/var", "/opt", "/proc", "/sys", "/dev", "/root", "/boot", "/bin",
                "/sbin", "/lib", "/lib64", "/run", "/srv", "/tmp")


class SessionError(Exception):
    pass


class NotFoundError(SessionError):
    pass


class ImportCut(SessionError):
    """An import whose bytes did not all arrive: the connection cannot be used for another request."""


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


# Places under a system tree that are people's own: a home that lives in /var (Fedora Silverblue and Kinoite keep
# /home as a link to /var/home), removable drives the desktop mounts for you, and the per-user runtime folder.
OWN_PLACES = re.compile(r"/var/home/[^/]+/.+|/run/media/[^/]+/[^/]+(/.*)?|/run/user/\d+/.+")
# Trees where a project folder a few levels down is ordinary (/opt/work/site, /srv/www/site): the tree and its
# first level stay off limits, deeper folders are a person's choice.
SHARED_TREES = ("/opt", "/srv")


def _system(real):
    """/, /home, the OS trees, /mnt and a whole drive under it (/mnt/c): never a project folder. gnoc chat refuses /,
    /home and the OS trees as well. Your own home is never a system folder wherever it really is, and neither is
    anything under it: 0.1 refused every folder on a system whose home is under /var."""
    home = os.path.realpath(os.path.expanduser("~"))
    if home not in ("/", "", "/home", "/var/home") and home not in SYSTEM_ROOTS and (
            real == home or real.startswith(home + "/")):
        return False
    if OWN_PLACES.fullmatch(real):
        return False
    for tree in SHARED_TREES:
        if real.startswith(tree + "/"):
            return real.count("/") < 3          # /opt/work is refused, /opt/work/site is a project
    return (real in SYSTEM_ROOTS or real in ("/home", "/mnt", "/var/home", "/run/media")
            or bool(re.fullmatch(r"/mnt/[^/]+", real))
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
    if not _utf8(real):
        raise SessionError("That folder's name is not valid UTF-8 text. Rename it, then pick it again.")
    return real


def _utf8(text):
    """Linux lets a name be any bytes; Python carries the odd ones as lone surrogates, which JSON, the window and
    gnoc chat's own state files cannot hold."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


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
                if e.name.startswith(".") or not _utf8(e.name):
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


def _snippet(body, m, ev, before=60, after=100):
    """Up to `before` characters ahead of a match and `after` past it, on one line, with where the match is."""
    a, b = max(0, m.start() - before), min(len(body), m.end() + after)
    lead = "…" if a else ""
    text = lead + body[a:b].replace("\n", " ").replace("\r", " ") + ("…" if b < len(body) else "")
    return {"seq": ev.get("seq"), "t": ev.get("t"), "text": text, "at": m.start() - a + len(lead),
            "len": m.end() - m.start()}


# Characters that change how the rest of a line is drawn (bidi overrides and isolates) or are not drawn at all
# (zero-width ones), and control characters. A session's name is shown in the sidebar, in search results and in the
# Archive question; with these in it, what is drawn need not be what it says. Half of a character pair ("\ud800",
# which JSON can carry) cannot be written to disk as text.
INVISIBLE = re.compile("[\x00-\x1f\x7f-\x9f­؜᠎​-‏‪-‮⁠-⁤⁦-⁩"
                       "﻿\ud800-\udfff]")


def clean_title(text):
    t = re.sub(r"\s+", " ", INVISIBLE.sub(" ", str(text or ""))).strip()
    return (t[: TITLE_MAX - 1] + "…") if len(t) > TITLE_MAX else t


def _kill_group(proc, grace=3.0):
    """End everything in a worker's process group: TERM, a moment, then KILL. The worker is the group's leader
    (start_new_session), so the group id is its pid."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        if sig == signal.SIGTERM:
            deadline = time.time() + grace
            while time.time() < deadline:
                try:
                    os.killpg(proc.pid, 0)
                except (ProcessLookupError, PermissionError):
                    return
                if proc.poll() is not None and not _group_alive(proc.pid):
                    return
                time.sleep(0.05)


def _tree(root):
    """(pid, start time) of every live process below `root` by parent pid. The start time tells a process from a
    later one that was given the same pid."""
    rows = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="ascii", errors="replace") as fh:
                rest = fh.read().rsplit(")", 1)[1].split()
            if rest[0] != "Z":
                rows[int(name)] = (int(rest[1]), rest[19])
        except (OSError, IndexError, ValueError):
            continue
    out, todo = [], [root]
    while todo:
        parent = todo.pop()
        for pid, (ppid, started) in rows.items():
            if ppid == parent:
                out.append((pid, started))
                todo.append(pid)
    return out


def _end_tree(snapshot):
    """KILL what is left of a snapshot taken by _tree(), skipping any pid that now names a different process."""
    for pid, started in snapshot:
        try:
            with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
                if fh.read().rsplit(")", 1)[1].split()[19] != started:
                    continue
            os.kill(pid, signal.SIGKILL)
        except (OSError, IndexError):
            continue


def _group_alive(pgid):
    """True while any process other than a zombie is left in the group."""
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat", encoding="ascii", errors="replace") as fh:
                    rest = fh.read().rsplit(")", 1)[1].split()
            except (OSError, IndexError):
                continue
            if len(rest) > 2 and rest[0] != "Z" and rest[2] == str(pgid):
                return True
    except OSError:
        return True
    return False


class Session:
    def __init__(self, sup, meta):
        self.sup = sup
        self.id = meta["id"]
        self.meta = meta
        self.events = []
        self.seq = 0
        self.cv = threading.Condition()
        self.proc = None
        self.lock = threading.RLock()
        self.last_used = time.time()
        self.status = "idle"
        self.pending = {}       # approval id -> event
        self.model_requests = {}  # worker request id -> [Event, reply]; see _ask()
        self.review_lock = threading.Lock()   # one Keep, Undo or Commit at a time, and no message during one
        self.model = meta.get("model", "")
        self.ready = False          # the running worker has said "ready"
        self.started = 0.0          # when it was started
        self.open_turn = None       # the turn the worker is in, if any
        self.sending = False        # a message is being handed to the worker
        self.info = {}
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
            with open(self.log_path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(ev, dict) and isinstance(ev.get("seq"), int):
                        self.events.append(ev)
                        self.seq = max(self.seq, ev["seq"])
                        if ev.get("t") == "status":
                            self.info = {k: ev[k] for k in STATUS_KEYS if k in ev}
        except OSError:
            pass
        self.events.sort(key=lambda e: e["seq"])     # a log written before 0.2 could hold two lines out of order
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

    def _append(self, ev, persist=True):
        # One lock for the number, the list and the file: an event is on disk in the order of its number (the
        # reader thread and a request thread both append), and trimming cannot lose a line written beside it.
        with self.cv:
            self.seq += 1
            ev = dict(ev, seq=self.seq)
            self.events.append(ev)
            if len(self.events) > EVENTS_KEEP:
                del self.events[: len(self.events) - EVENTS_KEEP]
            if not persist:
                self.cv.notify_all()
                return ev
            try:
                paths.ensure(self.dir)
                with open(self.log_path, "a", encoding="utf-8", errors="replace") as fh:
                    fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
                if os.path.getsize(self.log_path) > LOG_MAX_BYTES:
                    self._trim_log()
            except OSError:
                pass        # a full disk loses the log line, never the turn: the event is still in memory
            self.cv.notify_all()
        return ev

    def _trim_log(self):
        with open(self.log_path, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        tmp = self.log_path + ".tmp"
        with open(tmp, "w", encoding="utf-8", errors="replace") as fh:
            fh.writelines(lines[len(lines) // 2:])
        os.replace(tmp, self.log_path)

    def _drop_drafts(self, tid):
        """A turn's streamed draft is only a preview of its answer: once the answer (or the end of the turn) is here,
        its pieces leave memory, so a window opened later replays the answer and not hundreds of fragments. They were
        never written to disk."""
        with self.cv:
            self.events = [e for e in self.events if not (e.get("t") == "stream" and e.get("id") == tid)]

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
        try:
            log = paths.open_log(os.path.join(paths.log_dir(), f"worker-{self.id}.log"))
        except OSError as e:
            raise SessionError(f"gnoc code could not write its log: {e.strerror or e}.") from None
        try:
            # -I: the session folder is the worker's working directory and is untrusted; isolated mode keeps it,
            # PYTHONPATH and user site-packages off the import path. gnoc chat's own venv packages stay on it.
            self.proc = subprocess.Popen(
                [python, "-I", os.path.join(paths.APP_DIR, "gnoccode", "worker.py"),
                 "--app", app, "--state", state, "--repo", self.meta["repo"]],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, cwd=self.meta["repo"], env=env,
                start_new_session=True, close_fds=True)
        except OSError as e:
            # the folder was deleted or renamed, or gnoc chat's Python is gone: say so (0.1 dropped the request)
            what = "This session's folder is no longer there" if not os.path.isdir(self.meta["repo"]) \
                else f"gnoc could not be started ({e.strerror or e})"
            raise SessionError(f"{what}. Start a new session, or run  gnoc-code doctor  in a terminal.") from None
        finally:
            log.close()
        self.ready = False
        self.started = time.time()
        self.status = "starting"
        threading.Thread(target=self._read, args=(self.proc,), name=f"gnoc-code-read-{self.id}", daemon=True).start()
        if self.meta.get("mode", "ask") != "ask":
            self._send({"t": "mode", "mode": self.meta["mode"]})

    def ensure_worker(self):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            self.last_used = time.time()

    def reap(self, now):
        """Stop the worker when it has sat idle for WORKER_IDLE_S, or was started and never became ready. Decided
        under the session's lock, the one message() holds, so a message that is arriving is never the one whose
        worker is taken away."""
        with self.lock:
            p = self.proc
            if p is None or p.poll() is not None:
                return
            stuck = not self.ready and now - self.started > WORKER_START_S
            idle = self.status == "idle" and now - self.last_used > WORKER_IDLE_S
            if not (stuck or idle):
                return
            if stuck:
                self._append({"t": "error", "text": "gnoc chat did not start within "
                                                    f"{WORKER_START_S // 60} minutes, so it was stopped. "
                                                    "Run  gnoc-code doctor  in a terminal to see why."})
            p = self._detach()      # decided and let go of in one step (the lock is re-entrant)
        self._end(p)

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
        # The worker closed its end, so it is gone or going. Whatever it left in its process group (a dev server, a
        # test watcher a tool started in the background) goes with it. Signalled BEFORE the worker is reaped: until
        # then its pid cannot be given to another process, so the group id still names this group and no other.
        _kill_group(proc)
        proc.wait()
        if self.proc is proc:
            self.pending.clear()
            self._fail_model_requests("gnoc stopped before it answered with its model list.")
            self.status = "stopped" if self.status != "error" else "error"
            if self.open_turn:
                self._append({"t": "turn_end", "id": self.open_turn, "ok": False,
                              "note": "gnoc stopped during this turn"})
                self.open_turn = None
            self._append({"t": "worker_exit", "code": proc.returncode})
            self.sup.touch(self)

    def _on_worker_event(self, ev):
        kind = ev["t"]
        self.last_used = time.time()      # a worker that is saying things is in use, however long the turn
        if kind in WORKER_REQUESTS:
            # An answer to a request (the model picker, the review panel) is metadata, not a transcript line: give
            # it to the waiting request only. _ask() removes the entry after it wakes, so the reply cannot be lost.
            with self.lock:
                slot = self.model_requests.get(str(ev.get("id")))
            if slot is not None:
                slot[1] = ev
                slot[0].set()
            return
        if kind == "ready":
            self.ready = True
            # "ready" can come after the first message was sent to a worker still starting: that turn is open
            if self.status == "starting":
                self.status = "idle"
            self.model = str(ev.get("model") or "")
            self.meta["model"] = self.model
            self.sup.save_index()
        elif kind == "status":
            # the worker's own account of the conversation: model, context, plan. Kept so a window that opens
            # later shows it without waiting for the next turn.
            self.info = {k: ev[k] for k in STATUS_KEYS if k in ev}
            model = str(ev.get("model") or "")
            if model and model != self.model:
                self.model = self.meta["model"] = model
                self.sup.save_index()
        elif kind == "turn_start":
            self.open_turn = ev.get("id")
            self.status = "working"
        elif kind == "approval":
            self.pending[str(ev.get("id"))] = ev
            self.status = "waiting"
        elif kind == "approval_done":
            self.pending.pop(str(ev.get("id")), None)
            self.status = "waiting" if self.pending else "working"
        elif kind == "turn_end":
            self.open_turn = None
            self.pending.clear()
            self.status = "idle"
        elif kind == "fatal":
            self.status = "error"
        elif kind == "progress":
            self._append(ev)
            return
        elif kind == "stream":
            # the answer as the model writes it: shown live, kept in memory until the answer replaces it, never on
            # disk, and not worth rewriting the session index for
            self._append(ev, persist=False)
            return
        if kind in ("answer", "turn_end"):
            self._drop_drafts(ev.get("id"))
        self._append(ev)
        self.sup.touch(self)

    # ------------------------------------------------------------------ actions
    def message(self, text):
        if not isinstance(text, str) or not text.strip():
            raise SessionError("Type a message first.")
        if len(text) > 32_000:
            raise SessionError("That message is too long (32,000 characters at most).")
        command = slash.is_command(text)
        shown = text
        if command:
            # A slash command: refused here, before a worker is even started, unless the window runs it (slash.py
            # has the list and why). The worker checks again. What is logged and shown never holds an API key.
            try:
                slash.check(text, custom=None)
            except slash.Refused as e:
                raise SessionError(str(e)) from None
            text = text.strip()
            shown = slash.mask(text)
        # One message at a time, decided and marked under the session's lock: two requests arriving together
        # cannot both pass the check, and the reaper cannot stop the worker between the check and the send.
        with self.lock:
            if self.status in ("working", "waiting") or self.sending:
                raise SessionError("gnoc is still working on the last message. Stop it or wait.")
            if self.review_lock.locked():
                raise SessionError("A change is being kept, undone or committed. Send again in a moment.")
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            self.last_used = time.time()
            self.sending = True
        try:
            tid = secrets.token_hex(6)
            self._append({"t": "user", "id": tid, "text": shown, **({"cmd": True} if command else {})})
            if not command and not self.meta.get("title_set"):
                self.meta["title"] = clean_title(text) or "New session"
                self.meta["title_set"] = True
            # "working" before the line goes out: the worker's answer can come back before _send returns, and a
            # status written after it would leave the session saying working for good (0.1 wrote it after).
            before, self.status = self.status, "working"
            self.open_turn = tid        # open from here, not from the worker's turn_start: a worker that never
            try:                        # starts must still leave a turn that is closed when it is stopped
                self._send({"t": "command" if command else "turn", "id": tid, "text": text})
            except SessionError:
                self.status = before
                self.open_turn = None
                self._append({"t": "turn_end", "id": tid, "ok": False,
                              "note": "gnoc was not running, so this was not sent"})
                raise
        finally:
            self.sending = False
        self.sup.touch(self)
        return tid

    def _fail_model_requests(self, why):
        """Wake every picker request still waiting: its worker will not answer now.

        The entries stay until models() takes its own out: clearing them here would make the waiter see
        an unknown id and report a generic timeout instead of the real reason."""
        with self.lock:
            slots = list(self.model_requests.values())
        for slot in slots:
            slot[1] = {"error": why}
            slot[0].set()

    def _ask(self, kind, timeout, silent):
        """Ask the worker one read-only question and wait for its answer. `silent` is what a non-answer is called."""
        mid = secrets.token_hex(6)
        ev = threading.Event()
        with self.lock:
            self.model_requests[mid] = [ev, None]
        try:
            self._send({"t": kind, "id": mid})
            ev.wait(timeout)
        except SessionError:
            with self.lock:
                self.model_requests.pop(mid, None)
            raise
        with self.lock:
            slot = self.model_requests.pop(mid, None)
        if slot is None or slot[1] is None:
            raise SessionError(silent)
        if slot[1].get("error"):
            raise SessionError(str(slot[1]["error"]))
        return slot[1]

    def models(self, timeout=25.0):
        """gnoc chat's model catalogue for the window's picker, read by this session's own worker.

        The worker builds it off its turn thread, so a model server that is slow or down costs the
        picker a wait, never a frozen message. The request is read-only; choosing a row is still the
        `/model` command, which validates the name and stores the choice exactly as the terminal does.
        """
        self.ensure_worker()
        got = self._ask("models", timeout, "gnoc chat did not answer with its model list. Try again.")
        return {k: got.get(k) for k in ("rows", "current", "missing")}

    def gnoc_changes(self, timeout=4.0):
        """The files gnoc chat wrote in this conversation (its own /changes record), or None when that cannot be
        told now. Asked only of a worker that is already running: looking at the review panel never starts one."""
        p = self.proc
        if p is None or p.poll() is not None or not self.ready:
            return None
        try:
            got = self._ask("gnoc_changes", timeout, "no answer")
        except SessionError:
            return None
        rows = got.get("rows")
        return rows if isinstance(rows, list) else None

    # ------------------------------------------------------------------ the review panel
    def _review_guard(self):
        # decided under the lock message() holds for its own check, so a message and a click cannot both pass
        with self.lock:
            if self.status in ("working", "waiting") or self.sending:
                raise SessionError("gnoc is working in this folder. Wait for it, or press Stop, then try again.")
            if not self.review_lock.acquire(blocking=False):
                raise SessionError("Another change is being kept, undone or committed. Try again in a moment.")

    def review(self):
        out = gitsafe.review(self.meta["repo"])
        gnoc = self.gnoc_changes()
        if gnoc is not None:
            out["gnoc"] = [{"path": str(r.get("path") or "")[:4096], "state": str(r.get("state") or "")[:12],
                            "adds": int(r.get("adds") or 0), "dels": int(r.get("dels") or 0)}
                           for r in gnoc[:500] if isinstance(r, dict)]
        out["busy"] = self.status in ("working", "waiting")
        return out

    def review_act(self, action, path, hunk=None):
        """Keep, Undo or Unkeep a hunk or a file: the person's own click, so not one of gnoc's actions and not an
        approval. Refused while gnoc is working, so a click never races a write the agent is making."""
        self._review_guard()
        try:
            gitsafe.act(self.meta["repo"], action, path, hunk)
        except gitsafe.ReviewError as e:
            raise SessionError(str(e)) from None
        finally:
            self.review_lock.release()
        self._append({"t": "review", "action": action, "path": str(path)[:4096], "hunk": bool(hunk)})
        self.sup.touch(self)

    def review_commit(self, message, everything=False):
        self._review_guard()
        try:
            got = gitsafe.commit(self.meta["repo"], message, everything is True)
        except gitsafe.ReviewError as e:
            raise SessionError(str(e)) from None
        finally:
            self.review_lock.release()
        self._append({"t": "commit", "commit": got["commit"], "subject": got["subject"]})
        self.sup.touch(self)
        return got

    # ------------------------------------------------------------------ the sidebar
    def rename(self, title):
        if not isinstance(title, str) or len(title) > 1000:
            raise SessionError("Give the session a name of at most 80 characters.")
        t = clean_title(title)
        if not t:
            raise SessionError("Give the session a name.")
        self.meta["title"] = t
        self.meta["title_set"] = True    # a named session keeps its name: the first message no longer sets it
        self.sup.save_index()

    def set_pinned(self, pinned):
        if pinned is True:
            self.meta["pinned"] = True
        else:
            self.meta.pop("pinned", None)
        self.sup.save_index()

    def import_file(self, name, stream, length):
        """Copy one file the person picked in the window into this session's folder, as (name used, bytes).
        The name is theirs but only as a name: no folders in it, nothing Windows cannot hold, not a hidden file
        (a .gitattributes or .envrc dropped into a project changes what tools do there). It never replaces a
        file: a name that is taken gets " (2)". The bytes are read as they arrive and never held whole."""
        if not isinstance(name, str):
            raise SessionError("That file has no name.")
        name = name.strip()
        check_name(name)
        if name.startswith("."):
            raise SessionError("A hidden file (its name starts with a dot) is not imported. Rename it first.")
        if not _utf8(name):
            raise SessionError("That file's name is not valid UTF-8 text. Rename it first.")
        if not isinstance(length, int) or length < 0 or length > IMPORT_MAX_BYTES:
            raise SessionError(f"That file is larger than {IMPORT_MAX_BYTES >> 20} MB, the most one import takes.")
        folder = os.path.realpath(self.meta["repo"])
        if not os.path.isdir(folder):
            raise SessionError("This session's folder is no longer there.")
        stem, ext = os.path.splitext(name)
        used, n, fd = name, 1, None
        while fd is None:
            try:
                fd = os.open(os.path.join(folder, used), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            except FileExistsError:
                n += 1
                if n > 200:
                    raise SessionError("There are too many files of that name in the folder already.") from None
                used = f"{stem} ({n}){ext}"
            except OSError as e:
                raise SessionError(f"Could not write {used}: {e.strerror or e}.") from None
        path, got = os.path.join(folder, used), 0
        try:
            with os.fdopen(fd, "wb") as out:
                while got < length:
                    chunk = stream.read(min(1 << 16, length - got))
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
        except OSError as e:
            got = -1
            why = e.strerror or str(e)
        if got != length:
            try:
                os.remove(path)         # half a file is not an import
            except OSError:
                pass
            raise ImportCut("The upload stopped before the whole file arrived." if got >= 0
                            else f"Could not write {used}: {why}.")
        self._append({"t": "import", "name": used, "bytes": got})
        self.sup.touch(self)
        return used, got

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
        """Stop this session's worker and everything it started. The worker is let go of first, under the
        session's lock, so a message that arrives while it is shutting down starts a fresh one instead of being
        written to a pipe that is closing."""
        self._end(self._detach(), grace)

    def _detach(self):
        """Let go of the worker (under the lock) and say what that ends. Returns it, to be stopped outside the
        lock: stopping can take seconds, and a message must not wait on it."""
        with self.lock:
            p, self.proc = self.proc, None
            if p is not None and self.open_turn:
                self._append({"t": "turn_end", "id": self.open_turn, "ok": False,
                              "note": "gnoc was stopped during this turn"})
                self.open_turn = None
            if p is not None:
                self.pending.clear()
                self._fail_model_requests("gnoc was stopped before it answered with its model list.")
                if self.status != "error":
                    self.status = "idle"
        return p

    @staticmethod
    def _end(p, grace=5.0):
        if p is None:
            return
        # What the worker's tools started, as it stands now. A tool's shell runs in a session of its own, so a
        # server it left running is not in the worker's group; the worker ends such processes itself as it exits
        # (worker.end_descendants), and these are ended here too in case it could not.
        left = _tree(p.pid)
        if p.poll() is None and p.stdin is not None:
            try:
                p.stdin.write(b'{"t": "shutdown"}\n')
                p.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass
            try:
                p.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                pass
        # the worker is gone or will not go by itself; it and anything it left in its group are ended
        _kill_group(p, grace=min(grace, 3.0))
        _end_tree(left)
        try:
            p.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass

    def public(self):
        return {"id": self.id, "title": self.meta.get("title") or "New session", "repo": self.meta["repo"],
                "created": self.meta.get("created"), "updated": self.meta.get("updated"),
                "status": self.status, "mode": self.meta.get("mode", "ask"), "model": self.model,
                "pinned": self.meta.get("pinned") is True,
                "pending": list(self.pending.values()), "info": dict(self.info)}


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

    def save_index(self, also=None):
        """Write the index. One writer at a time (it is read, changed and written back), and a write that fails
        (a full disk) is not an error to whoever asked: this runs on a session's reader thread, where 0.1 let it
        end the thread and leave the session saying working for good. The next save writes the whole index again."""
        with self.lock:
            rows = [dict(s.meta) for s in self.sessions.values()]
            old = paths.read_json(self._index_path(), {}) or {}
            archived = [m for m in (old.get("sessions", []) if isinstance(old, dict) else [])
                        if isinstance(m, dict) and m.get("archived")]
            if also is not None:
                archived.append(also)
            try:
                paths.write_json_private(self._index_path(), {"v": 1, "sessions": rows + archived[-500:]})
            except OSError:
                return False
        return True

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
        self.save_index(also=dict(sess.meta))

    def listing(self):
        with self.lock:
            rows = [s.public() for s in self.sessions.values()]
        # pinned first, each part newest first
        return sorted(rows, key=lambda r: (bool(r.get("pinned")), r.get("updated") or 0), reverse=True)

    def search(self, text, limit=40, per_session=3):
        """Sessions whose name, folder or conversation holds `text` (any case), newest first, each with up to
        `per_session` snippets around a match. Read from the events in memory, which are the whole log as it was
        loaded plus what came since; drafts and tool output are not searched, the answers and messages are."""
        if not isinstance(text, str) or not text.strip() or len(text) > SEARCH_MAX:
            raise SessionError(f"Search for 1 to {SEARCH_MAX} characters.")
        pat = re.compile(re.escape(text.strip()), re.IGNORECASE)
        out = []
        for row in self.listing():
            sess = self.sessions.get(row["id"])
            if sess is None:
                continue
            with sess.cv:
                events = list(sess.events)
            hits = []
            for ev in reversed(events):
                body = ev.get("text")
                if ev.get("t") not in SEARCH_KINDS or not isinstance(body, str):
                    continue
                m = pat.search(body)
                if m:
                    hits.append(_snippet(body, m, ev))
                    if len(hits) >= per_session:
                        break
            named = bool(pat.search(row["title"] or "") or pat.search(row["repo"] or ""))
            if hits or named:
                out.append({"id": row["id"], "title": row["title"], "repo": row["repo"], "updated": row["updated"],
                            "pinned": row["pinned"], "hits": hits})
                if len(out) >= limit:
                    break
        return out

    def busy(self):
        with self.lock:
            return any(s.status in ("working", "waiting", "starting") for s in self.sessions.values())

    def _reaper(self):
        while True:
            time.sleep(15)
            with self.lock:
                sessions = list(self.sessions.values())
            for s in sessions:
                try:
                    s.reap(time.time())
                except Exception:  # noqa: BLE001, S112 - the reaper outlives any one session's trouble
                    continue

    def shutdown(self):
        with self.lock:
            sessions = list(self.sessions.values())
        for s in sessions:
            s.stop_worker(grace=3.0)
