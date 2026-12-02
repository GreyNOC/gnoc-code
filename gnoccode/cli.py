"""gnoc-code: the command.

    gnoc-code              open gnoc code (first run: check and install what it needs, then open)
    gnoc-code setup        check and install what it needs; --yes answers yes to every question
    gnoc-code serve        run the server in this terminal (--port N, --no-open, --print-url, --idle-exit S)
    gnoc-code url          start the server if it is not running and print the URL that opens it
    gnoc-code doctor       say what is installed and what is not
    gnoc-code version      print the version
"""
import argparse
import fcntl
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from . import bootstrap, paths
from .sessions import SessionError, Supervisor

TERMINALS = (["x-terminal-emulator", "-e"], ["gnome-terminal", "--"], ["konsole", "-e"], ["xfce4-terminal", "-x"],
             ["kitty"], ["alacritty", "-e"], ["xterm", "-e"])
APP_BROWSERS = ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable", "chromium",
                "chromium-browser", "brave-browser")


# How gnoc code starts itself again: isolated (-I), with only its own folder added to the import path. See the
# launcher script for why -m is not used.
ENTRY = "import sys; sys.path.insert(0, sys.argv.pop(1)); from gnoccode.cli import main; sys.exit(main(sys.argv[1:]))"


def _engine():
    try:
        return bootstrap.engine()
    except bootstrap.SetupError as e:
        raise SessionError(str(e)) from e


def _url(port, token):
    return f"http://127.0.0.1:{port}/#t={token}"


# Proxies never apply to our own server on 127.0.0.1: a http_proxy without no_proxy would send the check elsewhere.
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _health(info):
    """The running server's /api/health answer, if server.json describes a live server of ours; else None."""
    if not isinstance(info, dict):
        return None
    try:
        os.kill(int(info["pid"]), 0)
    except (KeyError, ValueError, ProcessLookupError, PermissionError, TypeError, OverflowError):
        return None
    try:
        with _LOCAL.open(f"http://127.0.0.1:{int(info['port'])}/api/health", timeout=3) as r:
            got = json.loads(r.read(4096))
    except Exception:  # noqa: BLE001
        return None
    return got if isinstance(got, dict) and got.get("app") == "gnoc-code" else None


def _alive(info):
    """The running server described by server.json, if it is really ours and answering."""
    return _health(info) is not None


def _retire_other_version(info, health):
    """A server left running by another gnoc code version (an upgrade happened while it ran) serves that version's
    files, which the next install deletes. Stop it so this version starts, but only while it is idle: a turn in
    progress keeps it until the next launch. True when it is gone."""
    if health.get("version") == paths.VERSION or health.get("busy") is not False:
        return False
    try:
        os.kill(int(info["pid"]), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, ValueError, TypeError, OverflowError):
        return True
    deadline = time.time() + 10
    while time.time() < deadline:
        time.sleep(0.2)
        if _health(info) is None:
            return True
    return False


def _one_server():
    """The lock that makes this the only gnoc code server on this data folder, or None when another holds it.
    Two launches a moment apart (a double-click on the icon) each found no server and each started one; the two
    then wrote the same session index and event logs over each other. The lock is held for the server's life and
    goes with the process, however it ends."""
    path = os.path.join(paths.ensure(paths.data_dir()), "server.lock")
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def serve(port=0, open_window=True, print_url=False, idle_exit=0):
    from . import server as srv_mod
    lock = _one_server()
    if lock is None:
        # another server has this data folder: leave it to it. `gnoc-code url` and the launchers read its link
        # from server.json; someone who typed `gnoc-code serve` is told.
        for _ in range(40):
            info = paths.read_json(paths.server_file(), {})
            if _alive(info):
                if print_url:
                    print(_url(info["port"], info["token"]), flush=True)
                elif sys.stderr.isatty():
                    print("gnoc code is already running. Open it with  gnoc-code", file=sys.stderr)
                return 0
            time.sleep(0.25)
        print("Another gnoc code server holds this data folder but is not answering.", file=sys.stderr)
        return 4
    sup = Supervisor(_engine)
    token = secrets.token_urlsafe(32)
    app = srv_mod.App(sup, port, token, idle_exit=idle_exit, settings_reader=srv_mod.read_settings)
    try:
        srv = srv_mod.make_server(app, port=port)
    except OSError as e:
        # a port another program holds (serve --port N), or no loopback at all: a sentence, not a traceback
        print(f"gnoc code could not listen on 127.0.0.1:{port or 'any port'}: {e.strerror or e}. "
              + ("Pick another --port, or leave it out to let the system choose." if port else ""),
              file=sys.stderr, flush=True)
        sup.shutdown()
        os.close(lock)
        return 5
    # Find the Downloads folder now, off to the side: on WSL that asks Windows, which takes a second or two, and the
    # New session dialog wants it ready.
    threading.Thread(target=paths.downloads_dir, name="gnoc-code-downloads", daemon=True).start()
    paths.write_json_private(paths.server_file(), {"pid": os.getpid(), "port": app.port, "token": token,
                                                   "version": paths.VERSION, "started": round(time.time())})
    url = _url(app.port, token)
    if print_url:
        print(url, flush=True)
    elif sys.stderr.isatty():
        print(f"gnoc code {paths.VERSION} is running. Open it here (Ctrl-C to stop):\n  {url}",
              file=sys.stderr, flush=True)
    else:
        # stderr is a log file (the launchers start the server that way): the link carries the launch token and
        # a log is read for troubleshooting, so it gets the port and nothing more. `gnoc-code url` prints the link.
        print(f"gnoc code {paths.VERSION} is running on port {app.port}.", file=sys.stderr, flush=True)
    stop = threading.Event()

    def _bye(*_):
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _bye)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    t.start()
    if open_window:
        open_browser(url)
    try:
        while not stop.wait(2.0):
            if idle_exit and app.streams == 0 and not sup.busy() and time.time() - app.last_seen > idle_exit:
                break
    finally:
        app.stop.set()
        srv.shutdown()
        sup.shutdown()
        info = paths.read_json(paths.server_file(), {}) or {}
        if info.get("pid") == os.getpid():
            try:
                os.remove(paths.server_file())
            except OSError:
                pass
        os.close(lock)
    return 0


def running_url(start=True):
    info = paths.read_json(paths.server_file(), {})
    health = _health(info)
    if health is not None and not _retire_other_version(info, health):
        return _url(info["port"], info["token"])
    if not start:
        return None
    log = paths.open_log(os.path.join(paths.log_dir(), "server.log"))
    try:
        subprocess.Popen([sys.executable, "-I", "-c", ENTRY, paths.APP_DIR, "serve", "--no-open", "--idle-exit", "900"],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                         cwd=os.path.expanduser("~"))
    finally:
        log.close()
    deadline = time.time() + 15
    while time.time() < deadline:
        time.sleep(0.25)
        info = paths.read_json(paths.server_file(), {})
        if _alive(info):
            return _url(info["port"], info["token"])
    raise SystemExit("gnoc code's server did not start. See " + os.path.join(paths.log_dir(), "server.log"))


def open_browser(url):
    """An app window (no tabs or address bar) when a Chromium-family browser is installed, else the default
    browser. The token travels as a command-line argument to a process of this same user only."""
    for name in APP_BROWSERS:
        exe = shutil.which(name)
        if exe:
            subprocess.Popen([exe, f"--app={url}", "--new-window"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
    if not webbrowser.open(url):
        print(f"Open this in a browser:\n  {url}", file=sys.stderr)


def _setup_in_a_terminal():
    """Launched from the app menu with nothing set up and no terminal to ask in: open one for the setup."""
    me = [os.path.join(paths.APP_DIR, "gnoc-code"), "setup", "--then-open"]
    for term in TERMINALS:
        if shutil.which(term[0]):
            subprocess.Popen(term + me, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "gnoc code", "Run gnoc-code setup in a terminal to finish installing."])
    return False


def cmd_open(_args):
    if bootstrap.needs_setup():
        if not bootstrap.interactive():
            return 0 if _setup_in_a_terminal() else 3
        cmd_setup(argparse.Namespace(yes=False, then_open=False))
    open_browser(running_url())
    return 0


def cmd_setup(args):
    try:
        bootstrap.run(assume_yes=args.yes)
    except bootstrap.SetupError as e:
        bootstrap.say(f"\ngnoc code is not ready: {e}")
        if getattr(args, "then_open", False) and bootstrap.interactive():
            input("Press Enter to close this window. ")
        return 1
    if getattr(args, "then_open", False):
        open_browser(running_url())
    return 0


def cmd_doctor(_args):
    ok = True
    print(f"gnoc code {paths.VERSION} at {paths.APP_DIR}")
    print(f"  Python {sys.version.split()[0]}: {'ok' if sys.version_info >= (3, 10) else 'too old, needs 3.10+'}")
    print(f"  venv module: {'ok' if bootstrap.have_venv() else 'missing'}")
    print(f"  git: {shutil.which('git') or 'not installed (optional)'}")
    app = bootstrap.find_gnoc_chat()
    print(f"  gnoc chat: {app or 'not installed'}" + (f" ({bootstrap.app_version(app)})" if app else ""))
    py = bootstrap.venv_python()
    print(f"  gnoc chat environment: {'ok' if os.path.exists(py) else 'not set up'}")
    print(f"  setup recorded: {'no, run gnoc-code setup' if bootstrap.needs_setup() else 'yes'}")
    info = paths.read_json(paths.server_file(), {})
    print(f"  server: {'running on port ' + str(info['port']) if _alive(info) else 'not running'}")
    print(f"  data: {paths.data_dir()}")
    ok = bool(app) and not bootstrap.needs_setup()
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gnoc-code", description="gnoc code, the desktop window for gnoc chat")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("open")
    s = sub.add_parser("setup")
    s.add_argument("--yes", action="store_true", help="answer yes to every question")
    s.add_argument("--then-open", action="store_true", help=argparse.SUPPRESS)
    v = sub.add_parser("serve")
    v.add_argument("--port", type=int, default=0)
    v.add_argument("--no-open", action="store_true")
    v.add_argument("--print-url", action="store_true")
    v.add_argument("--idle-exit", type=int, default=0, help="stop after this many idle seconds (0: never)")
    u = sub.add_parser("url")
    u.add_argument("--no-start", action="store_true")
    sub.add_parser("doctor")
    sub.add_parser("version")
    args = ap.parse_args(argv)
    cmd = args.cmd or "open"
    if cmd == "version":
        print(paths.VERSION)
        return 0
    if cmd == "setup":
        return cmd_setup(args)
    if cmd == "doctor":
        return cmd_doctor(args)
    if cmd == "serve":
        if not 0 <= args.port <= 65535:
            ap.error("--port must be 0-65535")
        return serve(args.port, not args.no_open, args.print_url, max(0, args.idle_exit))
    if cmd == "url":
        if bootstrap.needs_setup():
            print("gnoc code is not set up yet: run gnoc-code setup", file=sys.stderr)
            return 3
        url = running_url(start=not args.no_start)
        if not url:
            return 1
        print(url)
        return 0
    return cmd_open(args)
