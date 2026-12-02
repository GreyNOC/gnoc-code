"""Where gnoc code keeps its own files. Nothing here is shared with gnoc chat's workspace (~/.gnoc) or keys
(~/.config/gnoc): gnoc code reads those only through gnoc chat itself, inside a session worker."""
import json
import os
import re
import subprocess
import tempfile
import threading

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _version():
    try:
        with open(os.path.join(APP_DIR, "VERSION"), encoding="utf-8") as fh:
            return fh.read().strip() or "dev"
    except OSError:
        return "dev"


VERSION = _version()


def data_dir():
    explicit = os.environ.get("GNOC_CODE_HOME")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "gnoc-code")


def ensure(path):
    """Make a folder of gnoc code's own, owner-only. os.makedirs gives its mode to the last folder alone, so every
    missing level is made here one at a time: 0.1 left sessions/ group- and world-readable under a loose umask."""
    path = os.path.abspath(path)
    missing = []
    probe = path
    while not os.path.isdir(probe):
        missing.append(probe)
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    for folder in reversed(missing):
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            continue
        try:
            os.chmod(folder, 0o700)     # mkdir's mode is cut by the umask; this is not
        except OSError:
            pass                        # a drive that keeps no modes (a Windows drive under WSL)
    return path


def open_log(path):
    """A log of gnoc code's own, opened for appending and readable only by its owner (it can hold folder names,
    and before 0.2 the server's log held the launch link)."""
    ensure(os.path.dirname(path))
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    return os.fdopen(fd, "ab")


def setup_file():
    return os.path.join(data_dir(), "setup.json")


def server_file():
    return os.path.join(data_dir(), "server.json")


def sessions_dir():
    return os.path.join(data_dir(), "sessions")


def log_dir():
    return os.path.join(data_dir(), "logs")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json_private(path, obj):
    """Write owner-only from the first byte: the file is created 0600 in the same folder and renamed into
    place, so no other local user can read it, not even for an instant (gnoc chat's key files learnt this)."""
    folder = ensure(os.path.dirname(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=1, sort_keys=True)
            fh.write("\n")
            # on disk before the rename: a power cut after os.replace must find the new file whole, not empty
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass        # a file system that cannot sync still gets the write; only the guarantee is lost
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- the Downloads folder
# A project folder named in the New session dialog (or none at all) is made in Downloads, where the person can find
# it. On WSL that is the WINDOWS Downloads folder, the one Explorer shows, not a ~/Downloads inside Linux.
_DOWNLOADS: list[str] = []
_DOWNLOADS_LOCK = threading.Lock()
WINDOWS_PS = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def on_wsl():
    try:
        with open("/proc/version", encoding="utf-8") as fh:
            return "microsoft" in fh.read().lower()
    except OSError:
        return False


def windows_to_wsl(text, mnt="/mnt"):
    """C:\\Users\\me\\Downloads (or C:/Users/...) as the WSL path /mnt/c/Users/me/Downloads, when that drive is
    mounted; otherwise None. Only a plain drive path converts: never \\\\server\\share or a device path."""
    m = re.fullmatch(r"([A-Za-z]):[\\/](.*)", str(text or "").strip())
    if not m:
        return None
    drive = os.path.join(mnt, m.group(1).lower())
    if not os.path.isdir(drive):
        return None
    rest = [p for p in re.split(r"[\\/]+", m.group(2)) if p]
    return os.path.join(drive, *rest)


def _windows_downloads(mnt="/mnt", user=None):
    """The Windows user's Downloads folder as a WSL path. Windows knows where it really is (it can be moved, or into
    OneDrive), so it is asked first through WSL's interop; without interop, the usual places are tried."""
    if os.path.exists(WINDOWS_PS):
        script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                  "(New-Object -ComObject Shell.Application).NameSpace('shell:Downloads').Self.Path")
        try:
            out = subprocess.run([WINDOWS_PS, "-NoProfile", "-NonInteractive", "-Command", script],
                                 capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
                                 cwd="/mnt/c" if os.path.isdir("/mnt/c") else "/")
            lines = out.stdout.decode("utf-8", "replace").strip().splitlines()
            got = windows_to_wsl(lines[-1].strip(), mnt) if lines else None
            if got and os.path.isdir(got):
                return got
        except (OSError, subprocess.SubprocessError):
            pass
    users = os.path.join(mnt, "c", "Users")
    me = user or os.environ.get("USER") or ""
    mine = os.path.join(users, me, "Downloads")
    if me and os.path.isdir(mine):
        return mine
    try:
        found = [os.path.join(users, u, "Downloads") for u in sorted(os.listdir(users))
                 if u not in ("Public", "Default", "Default User", "All Users")
                 and os.path.isdir(os.path.join(users, u, "Downloads"))]
    except OSError:
        found = []
    return found[0] if len(found) == 1 else None


def _xdg_downloads():
    """The desktop's Downloads folder (XDG user-dirs), else ~/Downloads."""
    home = os.path.expanduser("~")
    cfg = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "user-dirs.dirs")
    try:
        with open(cfg, encoding="utf-8") as fh:
            for line in fh:
                m = re.fullmatch(r'\s*XDG_DOWNLOAD_DIR="([^"]*)"\s*', line)
                if m:
                    v = m.group(1).replace("$HOME", home)
                    if v.startswith("/") and os.path.normpath(v) != home:
                        return os.path.normpath(v)
    except OSError:
        pass
    return os.path.join(home, "Downloads")


def downloads_dir(wait=True):
    """Where new project folders go. GNOC_CODE_DOWNLOADS overrides it. Found once per server (asking Windows takes a
    second or two), then remembered. With wait=False: the answer if known, else "" (and nothing is started)."""
    explicit = os.environ.get("GNOC_CODE_DOWNLOADS")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    if _DOWNLOADS:
        return _DOWNLOADS[0]
    if not wait:
        return ""
    with _DOWNLOADS_LOCK:
        if not _DOWNLOADS:
            _DOWNLOADS.append((on_wsl() and _windows_downloads()) or _xdg_downloads())
    return _DOWNLOADS[0]
