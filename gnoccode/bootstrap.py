"""First run: find or install what gnoc code needs, and say plainly what is missing.

gnoc code is a window onto gnoc chat, so the one real dependency is a working gnoc chat: its program files and
its private Python environment. On a machine without it, this offers to install the current signed release
from the GreyNOC download page, and installs nothing unless:

  * manifest.json carries a valid Ed25519 signature from the GreyNOC release key (the public half is pinned
    below; it is the key gnoc chat's own updater pins), and names itself a gnoc-chat release;
  * the package matches the size and SHA-256 that signed manifest gives it, checked while it downloads;
  * the tarball holds only plain files and folders under its one top-level folder.

System packages (Python's venv module, git) are only ever installed after asking, with the distribution's own
package manager, and never when there is nobody at a terminal to ask: then the exact command is printed.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

from . import ed25519, mldsa, paths

RELEASE_KEY = "8a983eb6c416a99d923943f04ca20195c95c3c2d99cd895c00e838dfdf2ce0b9"
DOWNLOADS = "https://chat.grey-noc.com/downloads/gnoc-chat/"
MANIFEST_MAX = 64 * 1024
PACKAGE_MAX = 512 * 1024 * 1024
UA = "gnoc-code-setup"
VERSION_RE = re.compile(r"^\d{4}\.\d{1,2}\.\d{1,2}(\.\d+)?$|^\d+\.\d+\.\d+$")
# The oldest gnoc chat release this gnoc code was run against. A signature says a release is GreyNOC's, not that
# it is current: an older signed release, with a defect since fixed, served again from the download address would
# verify. Nothing older than this is installed by the first run.
MIN_GNOC_CHAT = "2026.11.27.1"


class SetupError(Exception):
    pass


def _release_key():
    # The test suite signs its own fixture releases. Only an explicit testing switch lets it swap the key, so a
    # stray variable in someone's shell can never make gnoc code trust another signer.
    if os.environ.get("GNOC_CODE_TESTING") == "1" and os.environ.get("GNOC_CODE_TEST_RELEASE_KEY"):
        return bytes.fromhex(os.environ["GNOC_CODE_TEST_RELEASE_KEY"])
    return bytes.fromhex(RELEASE_KEY)


def _base():
    if os.environ.get("GNOC_CODE_TESTING") == "1" and os.environ.get("GNOC_CODE_TEST_DOWNLOADS"):
        return os.environ["GNOC_CODE_TEST_DOWNLOADS"].rstrip("/") + "/"
    return DOWNLOADS


# --------------------------------------------------------------------------- talking to the person
def say(msg=""):
    print(msg, file=sys.stderr, flush=True)


def interactive():
    return sys.stdin.isatty() and sys.stderr.isatty()


def ask(question, assume_yes=False, default=True):
    if assume_yes:
        say(f"{question} yes")
        return True
    if not interactive():
        return False
    hint = "[Y/n]" if default else "[y/N]"
    try:
        ans = input(f"{question} {hint} ").strip().lower()
    except EOFError:
        return False
    return default if not ans else ans in ("y", "yes")


# --------------------------------------------------------------------------- system packages
def package_manager():
    for pm, install in (("apt-get", ["apt-get", "install", "-y"]), ("dnf", ["dnf", "install", "-y"]),
                        ("zypper", ["zypper", "--non-interactive", "install"]),
                        ("pacman", ["pacman", "-S", "--needed", "--noconfirm"])):
        if shutil.which(pm):
            return pm, install
    return None, None


PACKAGES = {   # what to install for each missing piece, by package manager
    "venv": {"apt-get": ["python3-venv"], "dnf": ["python3"], "zypper": ["python3"], "pacman": ["python"]},
    "git": {"apt-get": ["git"], "dnf": ["git"], "zypper": ["git"], "pacman": ["git"]},
}


def install_system(piece, assume_yes=False):
    pm, cmd = package_manager()
    names = PACKAGES[piece].get(pm or "", [])
    if not pm or not names:
        say(f"  Install {piece} with your system's package manager, then run gnoc-code again.")
        return False
    sudo = [] if os.geteuid() == 0 else (["sudo"] if shutil.which("sudo") else None)
    if sudo is None:
        say(f"  Run as root:  {' '.join(cmd + names)}")
        return False
    full = sudo + cmd + names
    if not ask(f"  gnoc code needs {piece}. Run `{' '.join(full)}` now?", assume_yes):
        say(f"  Not installed. To do it yourself:  {' '.join(full)}")
        return False
    if pm == "apt-get":
        subprocess.run(sudo + ["apt-get", "update"], check=False)
    return subprocess.run(full, check=False).returncode == 0


def have_venv():
    p = subprocess.run([sys.executable, "-c", "import venv, ensurepip"], capture_output=True)
    return p.returncode == 0


# --------------------------------------------------------------------------- finding gnoc chat
def _is_app(d):
    return bool(d) and os.path.isfile(os.path.join(d, "gnoc-launcher")) and \
        os.path.isfile(os.path.join(d, "scripts", "gnoc_agent.py")) and \
        os.path.isfile(os.path.join(d, "scripts", "gnoc_gateway", "runner.py"))


def _vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return ()


def find_gnoc_chat():
    """gnoc chat's program folder, or None. The `gnoc` command on PATH wins: it is what the person runs."""
    cands = []
    found = shutil.which("gnoc")
    if found:
        cands.append(os.path.dirname(os.path.realpath(found)))
    setup = paths.read_json(paths.setup_file(), {}) or {}
    if setup.get("app"):
        cands.append(setup["app"])
    cands.append("/opt/gnoc-chat")
    # where gnoc chat's Windows installer puts it inside WSL
    cands.append(os.path.join(os.path.expanduser("~"), ".local", "share", "gnoc-chat", "app"))
    rel = os.path.join(os.path.expanduser("~"), ".local", "share", "gnoc-chat", "releases")
    try:
        names = sorted((n for n in os.listdir(rel) if n.startswith("gnoc-chat-")),
                       key=lambda n: _vtuple(n[len("gnoc-chat-"):]), reverse=True)
        cands.extend(os.path.join(rel, n) for n in names)
    except OSError:
        pass
    for d in cands:
        if _is_app(d):
            return os.path.realpath(d)
    return None


def venv_python():
    venv = os.environ.get("GNOC_VENV") or os.path.join(os.path.expanduser("~"), ".local", "share", "gnoc-chat", "venv")
    return os.path.join(venv, "bin", "python")


def app_version(app):
    try:
        with open(os.path.join(app, "VERSION"), encoding="utf-8") as fh:
            return fh.read().strip()[:40]
    except OSError:
        return ""


def ensure_engine_env(app):
    """gnoc chat builds its private environment on its own first run; do that run now, quietly, so the first
    gnoc code session does not wait a minute for it."""
    py = venv_python()
    stamp = os.path.join(os.path.dirname(os.path.dirname(py)), ".gnoc-requirements")
    if not (os.path.exists(py) and os.path.exists(stamp)):
        say("  Setting up gnoc chat's Python environment (one time, about a minute)...")
        env = dict(os.environ, GNOC_NO_UPDATE_CHECK="1")
        p = subprocess.run([os.path.join(app, "gnoc-launcher"), "help"], stdout=subprocess.DEVNULL, env=env)
        if p.returncode != 0 or not os.path.exists(py):
            raise SetupError("gnoc chat could not set up its Python environment. Run `gnoc help` in a terminal "
                             "to see why.")
    probe = ("import sys; sys.path.insert(0, sys.argv[1]); import gnoc_agent; "
             "from gnoc_gateway import runner; print('ok')")
    try:
        p = subprocess.run([py, "-I", "-c", probe, os.path.join(app, "scripts")], capture_output=True, timeout=180,
                           cwd=os.path.expanduser("~"), env=dict(os.environ, GNOC_NO_UPDATE_CHECK="1"))
    except subprocess.TimeoutExpired:
        raise SetupError("gnoc chat took too long to load. Run `gnoc doctor` in a terminal.") from None
    if p.stdout.decode(errors="replace").strip().splitlines()[-1:] != ["ok"]:
        tail = p.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["no output"]
        raise SetupError(f"gnoc chat is installed but does not load ({tail[0][:200]}). Run `gnoc doctor`.")
    return py


# --------------------------------------------------------------------------- the signed release
def _get(url, limit, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(limit + 1)
    if len(body) > limit:
        raise SetupError(f"{url} is larger than a release file can be")
    return body


def signed_manifest():
    base = _base()
    try:
        raw = _get(base + "manifest.json", MANIFEST_MAX)
        sig_text = _get(base + "manifest.json.sig", 1024).decode("ascii", "replace").strip()
    except SetupError:
        raise
    except Exception as e:  # noqa: BLE001 - network, DNS, TLS, HTTP
        raise SetupError(f"could not reach the gnoc chat download page ({type(e).__name__}: {e})") from e
    try:
        sig = base64.b64decode(sig_text, validate=True)
    except ValueError:
        sig = b""
    if not ed25519.verify(_release_key(), raw, sig):
        raise SetupError("the release on the download page is not signed with the GreyNOC release key; "
                         "nothing was downloaded")
    pq = mldsa.pinned_key()
    if pq:   # a copy that knows the release's post-quantum key takes nothing without that signature as well
        try:
            pq_sig = base64.b64decode(_get(base + mldsa.SIG_FILE, 8192).decode("ascii", "replace").strip(),
                                      validate=True)
        except Exception:  # noqa: BLE001 - missing, unreadable or not base64: all of them are "not signed"
            pq_sig = b""
        if not mldsa.verify(pq, raw, pq_sig, mldsa.CONTEXT_GNOC_CHAT):
            raise SetupError("the release on the download page is not signed with both GreyNOC release keys; "
                             "nothing was downloaded")
    try:
        m = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise SetupError("the release manifest is signed but is not JSON") from None
    if not isinstance(m, dict) or m.get("name") != "gnoc-chat" or not VERSION_RE.match(str(m.get("version", ""))):
        raise SetupError("the release manifest is signed but is not a gnoc chat release")
    got = _vtuple(m["version"])
    if got and got[0] >= 2000 and got < _vtuple(MIN_GNOC_CHAT):      # dated versions only: 2026.11.30
        raise SetupError(f"the download page offers gnoc chat {m['version']}, which is older than the oldest "
                         f"release this gnoc code works with ({MIN_GNOC_CHAT}); nothing was downloaded")
    return m


def download(meta, dest_dir):
    name = str(meta.get("file") or "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}", name):
        raise SetupError("the manifest names a package with an unsafe file name")
    size, want = meta.get("bytes"), str(meta.get("sha256") or "")
    if not isinstance(size, int) or not 0 < size <= PACKAGE_MAX or not re.fullmatch(r"[0-9a-f]{64}", want):
        raise SetupError("the manifest's size or hash for the package is not usable")
    final = os.path.join(dest_dir, name)
    h, got = hashlib.sha256(), 0
    req = urllib.request.Request(_base() + urllib.request.quote(name), headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r, open(final, "wb") as out:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                got += len(chunk)
                if got > size:
                    raise SetupError(f"{name} is larger than the release says")
                h.update(chunk)
                out.write(chunk)
    except SetupError:
        raise
    except Exception as e:  # noqa: BLE001
        raise SetupError(f"downloading {name} failed ({type(e).__name__}: {e})") from e
    if got != size or h.hexdigest() != want:
        os.remove(final)
        raise SetupError(f"{name} does not match the signed release (size or SHA-256); it was deleted")
    return final


def unpack(tar_path, version, releases):
    prefix = f"gnoc-chat-{version}"
    os.makedirs(releases, exist_ok=True)
    dest = os.path.join(releases, prefix)
    stage = tempfile.mkdtemp(prefix=f".{prefix}-", dir=releases)
    try:
        with tarfile.open(tar_path, "r:gz") as tf:
            for m in tf.getmembers():
                parts = m.name.split("/")
                if parts[0] != prefix or m.name.startswith("/") or ".." in parts or "\\" in m.name:
                    raise SetupError(f"the package holds an unexpected path ({m.name[:80]})")
                target = os.path.join(stage, *parts)
                if m.isdir():
                    os.makedirs(target, exist_ok=True)
                elif m.isfile():
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with tf.extractfile(m) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out)
                    os.chmod(target, 0o755 if m.mode & 0o100 else 0o644)
                else:
                    raise SetupError(f"the package holds something that is not a file ({m.name[:80]})")
        unpacked = os.path.join(stage, prefix)
        if not os.path.isfile(os.path.join(unpacked, "install.sh")):
            raise SetupError("the package has no install.sh")
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        os.replace(unpacked, dest)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return dest


def install_gnoc_chat(assume_yes=False):
    say("  gnoc code runs on gnoc chat, which is not installed here.")
    if not ask("  Download and install the current signed gnoc chat release now?", assume_yes):
        raise SetupError("gnoc chat is needed. Install it from https://chat.grey-noc.com/gnoc-chat and run "
                         "gnoc-code again.")
    m = signed_manifest()
    meta = (m.get("files") or {}).get("linux")
    if not isinstance(meta, dict):
        raise SetupError("the signed release has no Linux package")
    say(f"  Signature checked: gnoc chat {m['version']}.")
    work = tempfile.mkdtemp(prefix="gnoc-code-setup-")
    try:
        pkg = download(meta, work)
        say(f"  {meta['file']} matches the signed release (SHA-256 {meta['sha256'][:16]}...).")
        releases = os.path.join(os.path.expanduser("~"), ".local", "share", "gnoc-chat", "releases")
        app = unpack(pkg, m["version"], releases)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    say("  Running gnoc chat's own installer...")
    p = subprocess.run(["bash", os.path.join(app, "install.sh")], cwd=app)
    if p.returncode != 0:
        raise SetupError("gnoc chat's installer did not finish; its output above says why")
    return app


# --------------------------------------------------------------------------- the whole first run
def needs_setup():
    s = paths.read_json(paths.setup_file(), {}) or {}
    return not (s.get("gnoc_code_version") == paths.VERSION and _is_app(s.get("app")) and
                os.path.exists(str(s.get("python") or "")))


def run(assume_yes=False):
    """Check every dependency, install what is missing (asking first), and record what was found."""
    say(f"gnoc code {paths.VERSION}: checking what it needs")
    if sys.version_info < (3, 10):  # noqa: UP036 - a launcher bypassed with PYTHON= must still be told
        raise SetupError("gnoc code needs Python 3.10 or newer.")
    say(f"  Python {sys.version.split()[0]}: ok")
    if not have_venv():
        if not install_system("venv", assume_yes) or not have_venv():
            raise SetupError("Python's venv module is needed (on Debian and Ubuntu: python3-venv).")
    say("  Python venv module: ok")
    if shutil.which("git"):
        say("  git: ok")
    elif install_system("git", assume_yes) and shutil.which("git"):
        say("  git: installed")
    else:
        say("  git: not installed. gnoc code works without it, but the Changes view and gnoc's git tools need it.")
    app = find_gnoc_chat() or install_gnoc_chat(assume_yes)
    say(f"  gnoc chat {app_version(app) or '(unversioned)'}: {app}")
    py = ensure_engine_env(app)
    say("  gnoc chat's Python environment: ok")
    paths.write_json_private(paths.setup_file(), {
        "v": 1, "gnoc_code_version": paths.VERSION, "app": app, "python": py,
        "gnoc_chat_version": app_version(app), "checked_at": round(time.time())})
    say("  Ready. If gnoc chat has no model yet, run `gnoc setup` in a terminal once.")
    return app, py


def engine():
    """(gnoc chat app, its python) for a session worker, or SetupError."""
    s = paths.read_json(paths.setup_file(), {}) or {}
    app, py = s.get("app"), s.get("python")
    if _is_app(app) and py and os.path.exists(py):
        return app, py
    raise SetupError("gnoc code is not set up yet. Run `gnoc-code setup` in a terminal.")
