"""gnoc code's local server: the GUI's files, a small JSON API and a server-sent event stream.

Threat model, briefly (SECURITY.md has the long form). The server listens on 127.0.0.1 only. Anything else on
this machine can reach that port: another local user, a web page in any browser tab, a container. So:

  * On Linux the other end of every connection must belong to this user (or to root). The kernel says who owns
    a loopback connection (/proc/net/tcp), so another local user who has read the launch link out of a process
    list, or caught the cookie on a port of their own, is refused whatever they send. Not applied under WSL,
    where Windows reaches the server through a relay and the distribution has one user.
  * Nothing answers without the launch token. The launcher puts it in the URL's fragment, which a browser never
    sends to a server; the page posts it once in a header and gets an HttpOnly, SameSite=Strict cookie back.
  * The Host header must name this server (127.0.0.1:<port> or localhost:<port>). That defeats DNS rebinding,
    where a page on evil.example makes its own name resolve to 127.0.0.1.
  * A request that changes anything must also carry Origin = this server and a custom header. A cross-site
    form cannot set the header, and a cross-site fetch that sets it needs a preflight this server never grants.
  * The page runs under a strict CSP with no inline script, and builds every element with textContent, so
    text from a model, a file or a tool can never become markup.
  * Bodies are capped, sockets time out, and connections are counted.
"""
import hmac
import http.server
import json
import os
import re
import secrets
import signal
import socketserver
import subprocess
import threading
import time
import urllib.parse

from . import paths, slash
from .sessions import (ID_RE, IMPORT_MAX_BYTES, ImportCut, MissingFolder, NotFoundError, SessionError, browse,
                       places, plan_folder)

BODY_MAX = 64 * 1024
CONN_MAX = 64
SSE_KEEPALIVE_S = 15
COOKIE = "gnoc_code"
WEB_DIR = os.path.join(paths.APP_DIR, "web")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/owl.png": ("owl.png", "image/png"),
    "/favicon.ico": ("owl.ico", "image/x-icon"),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), usb=(), serial=()",
}
GIT_TIMEOUT_S = 10
GIT_OUT_MAX = 2 << 20


class App:
    """Everything the handler needs, so the handler holds no state of its own."""

    def __init__(self, sup, port, token, idle_exit=0, settings_reader=None):
        self.sup = sup
        self.port = port
        self.token = token
        self.cookies = {}            # cookie value -> issued at
        self.lock = threading.Lock()
        self.conns = threading.BoundedSemaphore(CONN_MAX)
        self.idle_exit = idle_exit
        self.last_seen = time.time()
        self.streams = 0
        self.settings_reader = settings_reader or (lambda: {})
        self.stop = threading.Event()
        # see the module's threat model: off under WSL, and GNOC_CODE_ALLOW_ANY_USER=1 turns it off by hand (a
        # server reached through a proxy that runs as some other service account)
        self.check_peer = (not paths.on_wsl()) and os.environ.get("GNOC_CODE_ALLOW_ANY_USER") != "1"

    @property
    def hosts(self):
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    @property
    def origins(self):
        return {f"http://{h}" for h in self.hosts}

    def issue_cookie(self):
        value = secrets.token_urlsafe(32)
        with self.lock:
            if len(self.cookies) >= 16:
                oldest = min(self.cookies, key=self.cookies.get)
                self.cookies.pop(oldest, None)
            self.cookies[value] = time.time()
        return value

    def cookie_ok(self, value):
        if not value:
            return False
        with self.lock:
            known = list(self.cookies)
        return any(hmac.compare_digest(value, k) for k in known)


def _cookie_from(header):
    for part in (header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value
    return ""


def _hex_addr(ip):
    """127.0.0.1 as /proc/net/tcp writes it: 0100007F."""
    return "".join(f"{int(o):02X}" for o in reversed(ip.split(".")))


ABSENT = "absent"


def peer_uid(client, server, table="/proc/net/tcp"):
    """Who owns the client end of a TCP connection to this server, as the kernel reports it: a uid, ABSENT when the
    table can be read and holds no ESTABLISHED row for the connection, or None when the table cannot be read at
    all. `client` and `server` are (ip, port).

    Only an established row (state 01) names an owner. Once a client has closed, the kernel lists its socket as
    uid 0: a client that sent its request and hung up at once would otherwise be taken for root, and a slow table
    (another user can open tens of thousands of sockets to make it one) gives it the time."""
    try:
        local = f"{_hex_addr(client[0])}:{int(client[1]):04X}"
        remote = f"{_hex_addr(server[0])}:{int(server[1]):04X}"
        with open(table, encoding="ascii", errors="replace") as fh:
            next(fh, None)
            for line in fh:
                f = line.split()
                if len(f) > 7 and f[1] == local and f[2] == remote:
                    return int(f[7]) if f[3] == "01" else ABSENT
    except (OSError, ValueError, IndexError, TypeError):
        return None
    return ABSENT


def peer_allowed(owner, me=None):
    """Only this user's own programs talk to the server. Root is let through (it can read everything here anyway).
    Where the kernel's table cannot be read at all, nothing can be told and the token, Host and Origin checks
    stand alone; where it can be read, a connection it does not list as established is refused."""
    me = os.getuid() if me is None else me
    return owner is None or (owner != ABSENT and owner in (me, 0))


class GitRefused(Exception):
    pass


def _run_capped(cmd, cap, timeout, env):
    """stdout of a command, at most `cap` bytes: past that, or past `timeout`, it is killed. None on failure.
    (subprocess's own capture reads everything into memory before any limit can apply.)"""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=env, start_new_session=True)
    except OSError:
        return None

    def kill():
        # the whole group: a child the command started holds the pipe open, and reading would wait for it
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            p.kill()

    killer = threading.Timer(timeout, kill)
    killer.daemon = True
    killer.start()
    try:
        out = p.stdout.read(cap + 1)
        cut = len(out) > cap
        if cut:
            kill()
        p.stdout.close()
        code = p.wait()
    except OSError:
        kill()
        p.wait()
        return None
    finally:
        killer.cancel()
    if cut:
        return out[:cap]
    return out if code == 0 else None


def _filter_overrides(repo, env):
    """-c options that switch off every content filter this repository's own configuration defines.

    `git status` and `git diff` run a file's clean filter to compare it, and a filter is a program named in
    configuration: a folder that arrives with its own .git (an unpacked archive, a copied tree) can name any
    program and have .gitattributes send every file through it. So each filter defined outside your own
    configuration (the repository's config, its worktree config, anything those include) is set to nothing on the
    command line, which outranks the repository. A filter from your own ~/.gitconfig or the system's (git-lfs) is
    yours and stays, unless the repository redefines it. A filter name that cannot be written on a command line
    is not worked around: git is not run on that repository at all."""
    base = ["git", "-C", repo, "config", "--includes", "--name-only", "--get-regexp", r"^filter\."]
    scoped = _run_capped(base[:4] + ["--show-scope"] + base[4:], 1 << 20, GIT_TIMEOUT_S, env)
    names = set()
    if scoped is not None:
        # split on "\n" alone: str.splitlines() also cuts at U+2028, U+0085, VT and FS, which a filter's name may
        # hold, and a name cut in two is overridden under neither half
        for line in scoped.decode("utf-8", "replace").split("\n"):
            scope, _, key = line.partition("\t")
            if scope not in ("global", "system") and key.startswith("filter.") and "." in key[7:]:
                names.add(key[7:].rsplit(".", 1)[0])
    else:
        # no --show-scope (git before 2.26), or no filters at all (exit 1): without scopes, every filter goes
        plain = _run_capped(base, 1 << 20, GIT_TIMEOUT_S, env)
        for key in (plain or b"").decode("utf-8", "replace").split("\n"):
            if key.startswith("filter.") and "." in key[7:]:
                names.add(key[7:].rsplit(".", 1)[0])
    out = []
    for name in sorted(names):
        if not name or re.search(r"[=\x00-\x1f\x7f-\x9f\u2028\u2029]", name) or len(name) > 200:
            raise GitRefused("this repository's git configuration defines a content filter gnoc code cannot "
                             "switch off, so gnoc code does not read it with git")
        for part, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")):
            out += ["-c", f"filter.{name}.{part}={value}"]
    return out


def _parse_status(status):
    """`git status --porcelain=v1 -z`: 'XY path', and for a rename or a copy the old path as the next field."""
    files, fields, i = [], status.split("\0"), 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if len(entry) <= 3:
            continue
        row = {"state": entry[:2], "path": entry[3:]}
        if entry[0] in "RC" or entry[1] in "RC":
            if i < len(fields):
                row["from"] = fields[i]
            i += 1
        files.append(row)
    return files


def git_changes(repo):
    """The session folder's changes against HEAD, read-only. A repo is untrusted input: its config can name
    an fsmonitor or a hook that runs a program, a diff driver or textconv that runs another, and a content filter
    that runs a third. All are switched off on the command line, which outranks the repo's own config, and
    submodules are not entered (git would run inside each with that submodule's own configuration)."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    for k in [k for k in env if k.startswith("GIT_") and k not in ("GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS")]:
        env.pop(k)      # GIT_DIR, GIT_WORK_TREE, GIT_CONFIG_*: this is about the folder, not the caller's shell
    # protocol.allow=never and GIT_NO_LAZY_FETCH: a repository marked as a partial clone fetches a missing object
    # while it diffs, and the fetch runs the program its remote's uploadpack names. Nothing here may fetch.
    env["GIT_NO_LAZY_FETCH"] = "1"
    base = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "diff.external=",
            "-c", "protocol.allow=never", "--no-optional-locks", "-C", repo]

    def run(*args, extra=()):
        out = _run_capped(base[:1] + list(extra) + base[1:] + list(args), GIT_OUT_MAX, GIT_TIMEOUT_S, env)
        return None if out is None else out.decode("utf-8", "replace")

    inside = run("rev-parse", "--is-inside-work-tree")
    if not inside or inside.strip() != "true":
        return {"git": False, "files": [], "diff": ""}
    try:
        off = _filter_overrides(repo, env)
    except GitRefused as e:
        return {"git": True, "branch": "", "files": [], "diff": "", "note": str(e)}
    head = run("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if head:
        branch = (run("rev-parse", "--abbrev-ref", "HEAD") or "").strip()
        against = "HEAD"
    else:
        # no commit yet, the usual state of a folder gnoc just made: the branch is still named, and the diff is
        # against the empty tree, so what has been added shows
        branch = (run("symbolic-ref", "--short", "-q", "HEAD") or "").strip()
        against = (run("hash-object", "-t", "tree", "/dev/null") or "").strip()
    status = run("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=all",
                 extra=off) or ""
    files = _parse_status(status)
    diff = ""
    if against:
        diff = run("diff", against, "--no-color", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all",
                   "-M", "--stat", "-p", extra=off) or ""
    return {"git": True, "branch": branch, "files": files[:2000], "diff": diff}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "gnoc-code"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30
    app: App   # set by make_server, on a subclass made for one server

    def log_message(self, fmt, *args):   # no request log: it would hold paths and session ids
        pass

    # ------------------------------------------------------------------ plumbing
    def _headers(self, status, ctype, length=None, extra=None):
        self.send_response(status)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        if length is not None:
            self.send_header("Content-Length", str(length))
        if self.close_connection:
            self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, status, obj, extra=None):
        # "replace": a path that is not UTF-8 (Linux allows any bytes in a name) must not end the connection
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8", "replace")
        self._headers(status, "application/json; charset=utf-8", len(body), extra)
        self.wfile.write(body)

    def _fail(self, status, message):
        self._json(status, {"error": message})

    def _host_ok(self):
        return self.headers.get("Host", "") in self.app.hosts

    def _authed(self):
        return self.app.cookie_ok(_cookie_from(self.headers.get("Cookie")))

    def _write_allowed(self):
        """For anything that changes state: our own origin, our custom header, and not a cross-site fetch."""
        if self.headers.get("Origin", "") not in self.app.origins:
            return False
        if self.headers.get("X-Gnoc-Code") != "1":
            return False
        site = self.headers.get("Sec-Fetch-Site")
        return site in (None, "same-origin")

    def _read_body(self):
        """Read the whole body before any answer. On a kept-alive connection, a body left unread is read as
        the start of the next request (found in the first browser test: 501 on '{}GET'). Too large, or no
        usable length: answer and close the connection rather than read on."""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return None
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return None
        if n < 0 or n > BODY_MAX:
            self.close_connection = True
            return None
        return self.rfile.read(n) if n else b""

    def _body(self, raw):
        if raw is None or "json" not in (self.headers.get("Content-Type") or ""):
            return None
        try:
            obj = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            return None
        return obj if isinstance(obj, dict) else None

    def handle(self):
        if not self.app.conns.acquire(blocking=False):
            try:
                self.request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        try:
            if self.app.check_peer and not peer_allowed(peer_uid(self.client_address, self.request.getsockname())):
                # another local user's program: nothing is read, nothing is answered but this
                self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            super().handle()
        except (ConnectionError, TimeoutError, OSError):
            pass
        finally:
            self.app.conns.release()

    def _guard(self, fn):
        """A failure nobody planned for is still an answer: 0.1 dropped the connection (a deleted session folder,
        a full disk), which the window showed as a request that never came back."""
        try:
            return fn()
        except (ConnectionError, TimeoutError):
            raise
        except Exception as e:  # noqa: BLE001 - say something rather than hang up
            self.close_connection = True
            try:
                return self._fail(500, f"gnoc code could not do that ({type(e).__name__}: {str(e)[:200]})")
            except Exception:  # noqa: BLE001 - the answer had already started: nothing more can be said
                return None

    def do_GET(self):
        return self._guard(self._get)

    def do_POST(self):
        return self._guard(self._post)

    # ------------------------------------------------------------------ GET
    def _get(self):
        if self.headers.get("Content-Length", "0") != "0" or self.headers.get("Transfer-Encoding"):
            self.close_connection = True   # a GET with a body: never leave it to be read as the next request
        if not self._host_ok():
            return self._fail(421, "wrong host")
        self.app.last_seen = time.time()
        url = urllib.parse.urlsplit(self.path)
        if url.path in STATIC:
            name, ctype = STATIC[url.path]
            try:
                with open(os.path.join(WEB_DIR, name), "rb") as fh:
                    body = fh.read()
            except OSError:
                return self._fail(404, "not found")
            self._headers(200, ctype, len(body))
            return self.wfile.write(body)
        if url.path == "/api/health":
            # busy: a turn is running or waiting on an approval. A newer gnoc code replaces an older server only
            # when it is not busy (cli.running_url), so an upgrade never cuts a turn off.
            return self._json(200, {"ok": True, "app": "gnoc-code", "version": paths.VERSION,
                                    "busy": bool(self.app.sup.busy())})
        if not url.path.startswith("/api/"):
            return self._fail(404, "not found")
        if not self._authed():
            return self._fail(401, "open gnoc code from its launcher")
        if url.path == "/api/state":
            setup = paths.read_json(paths.setup_file(), {}) or {}
            return self._json(200, {"version": paths.VERSION, "sessions": self.app.sup.listing(),
                                    "engine": {"gnoc_chat": setup.get("gnoc_chat_version", ""),
                                               "app": bool(setup.get("app"))},
                                    "home": os.path.expanduser("~"), "downloads": paths.downloads_dir(wait=False),
                                    "commands": slash.catalog()})
        if url.path == "/api/settings":
            return self._json(200, self.app.settings_reader())
        if url.path == "/api/browse":
            # The folder picker: one folder's subfolders, read only. Always 200, like /api/folder.
            text = (urllib.parse.parse_qs(url.query).get("path") or [""])[0]
            try:
                listing = browse(text)
            except SessionError as e:
                listing = {"error": str(e)}
            return self._json(200, dict(listing, places=places()))
        if url.path == "/api/folder":
            # What the New session box would do with this text: read only, nothing is created. Always 200, so a
            # half-typed path is not a failed request in the browser's console.
            text = (urllib.parse.parse_qs(url.query).get("path") or [""])[0]
            try:
                folder, action = plan_folder(text)
            except SessionError as e:
                return self._json(200, {"action": "error", "error": str(e)})
            return self._json(200, {"action": action, "path": folder})
        m = re.fullmatch(r"/api/sessions/([0-9a-f]{16})/(events|changes|models)", url.path)
        if not m:
            return self._fail(404, "not found")
        try:
            sess = self.app.sup.get(m.group(1))
        except SessionError as e:
            return self._fail(404, str(e))
        if m.group(2) == "changes":
            return self._json(200, git_changes(sess.meta["repo"]))
        if m.group(2) == "models":
            try:
                return self._json(200, sess.models())
            except SessionError as e:
                return self._fail(503, str(e))
        q = urllib.parse.parse_qs(url.query)
        first = (q.get("after") or ["0"])[0]
        after = int(first) if re.fullmatch(r"[0-9]{1,18}", first) else 0
        last = self.headers.get("Last-Event-ID") or ""
        if re.fullmatch(r"[0-9]{1,18}", last):      # str.isdigit() also says yes to "²", which int() refuses
            after = max(after, int(last))
        return self._stream(sess, after)

    def _stream(self, sess, after):
        self._headers(200, "text/event-stream; charset=utf-8", extra={"X-Accel-Buffering": "no"})
        self.close_connection = True
        with self.app.lock:
            self.app.streams += 1
        try:
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while not self.app.stop.is_set():
                events = sess.wait_events(after, SSE_KEEPALIVE_S)
                if not events:
                    self.wfile.write(b": keepalive\n\n")
                for ev in events:
                    after = ev["seq"]
                    data = json.dumps(ev, ensure_ascii=False)
                    self.wfile.write(f"id: {after}\ndata: {data}\n\n".encode("utf-8", "replace"))
                self.wfile.flush()
                self.app.last_seen = time.time()
        except (ConnectionError, TimeoutError, OSError):
            pass
        finally:
            with self.app.lock:
                self.app.streams -= 1
            self.app.last_seen = time.time()

    # ------------------------------------------------------------------ POST
    def _import(self, sid):
        """POST /api/sessions/<id>/files?name=<name>, the file's bytes as the body. The one request with a large
        body, so every check comes BEFORE a byte of it is read, and a refusal closes the connection instead of
        reading on. The bytes go straight to the session's folder; they are never held in memory."""
        self.close_connection = True          # until the whole body has been read
        if not self._host_ok():
            return self._fail(421, "wrong host")
        if not self._write_allowed():
            return self._fail(403, "refused")
        if not self._authed():
            return self._fail(401, "open gnoc code from its launcher")
        if self.headers.get("Transfer-Encoding"):
            return self._fail(411, "send the file with its length")
        length = self.headers.get("Content-Length") or ""
        if not re.fullmatch(r"[0-9]{1,12}", length):
            return self._fail(411, "send the file with its length")
        if int(length) > IMPORT_MAX_BYTES:
            return self._fail(413, f"that file is larger than {IMPORT_MAX_BYTES >> 20} MB, the most one import takes")
        name = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("name") or [""])[0]
        self.app.last_seen = time.time()
        try:
            used, got = self.app.sup.get(sid).import_file(name, self.rfile, int(length))
        except NotFoundError as e:
            return self._fail(404, str(e))
        except ImportCut as e:
            return self._fail(400, str(e))
        except SessionError as e:
            return self._fail(409, str(e))
        self.close_connection = False
        return self._json(201, {"name": used, "bytes": got})

    def _post(self):
        m = re.fullmatch(r"/api/sessions/([0-9a-f]{16})/files", urllib.parse.urlsplit(self.path).path)
        if m:
            return self._import(m.group(1))
        raw = self._read_body()
        if raw is None:
            return self._fail(413, "request too large")
        if not self._host_ok():
            return self._fail(421, "wrong host")
        if not self._write_allowed():
            return self._fail(403, "refused")
        self.app.last_seen = time.time()
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/api/auth":
            given = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            if not given or not hmac.compare_digest(given, self.app.token):
                time.sleep(0.25)
                return self._fail(401, "that launch link has expired: open gnoc code again")
            value = self.app.issue_cookie()
            cookie = f"{COOKIE}={value}; HttpOnly; SameSite=Strict; Path=/"
            return self._json(200, {"ok": True}, {"Set-Cookie": cookie})
        if not self._authed():
            return self._fail(401, "open gnoc code from its launcher")
        body = self._body(raw)
        if body is None:
            return self._fail(400, "bad request")
        try:
            return self._route_post(url.path, body)
        except NotFoundError as e:
            return self._fail(404, str(e))
        except SessionError as e:
            return self._fail(409, str(e))

    def _route_post(self, path, body):
        sup = self.app.sup
        if path == "/api/sessions":
            try:
                sess = sup.create(body.get("repo"), body.get("create") is True)
            except MissingFolder as e:
                # not there yet: the window asks the person, and sends create: true if they say yes
                return self._json(409, {"error": str(e), "missing": e.path})
            return self._json(201, dict(sess.public(), created_folder=sess.folder_created))
        m = re.fullmatch(r"/api/sessions/([0-9a-f]{16})/(message|approve|interrupt|mode|archive)", path)
        if not m or not ID_RE.match(m.group(1)):
            return self._fail(404, "not found")
        sess = sup.get(m.group(1))
        action = m.group(2)
        if action == "message":
            return self._json(202, {"id": sess.message(body.get("text"))})
        if action == "approve":
            sess.approve(body.get("id"), body.get("yes") is True)
            return self._json(200, {"ok": True})
        if action == "interrupt":
            sess.interrupt()
            return self._json(200, {"ok": True})
        if action == "mode":
            sess.set_mode(body.get("mode"))
            return self._json(200, {"ok": True})
        sup.archive(sess.id)
        return self._json(200, {"ok": True})

    def do_PUT(self):
        self.close_connection = True
        self._fail(405, "method not allowed")

    do_DELETE = do_PATCH = do_PUT

    def do_OPTIONS(self):   # never grant a preflight: that is what makes the custom header a CSRF check
        self.close_connection = True
        self._fail(403, "refused")


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def make_server(app, host="127.0.0.1", port=0):
    handler = type("BoundHandler", (Handler,), {"app": app})
    srv = _Server((host, port), handler)
    app.port = srv.server_address[1]
    return srv


def read_settings():
    """What the Settings page shows: gnoc chat's permission rules, read-only. The file belongs to gnoc chat
    (~/.gnoc/permissions.json, or GNOC_HOME); editing stays with /permissions in the terminal, which knows the
    rule grammar. A broken file shows as no rules, as it does in gnoc chat."""
    home = os.environ.get("GNOC_HOME") or os.path.join(os.path.expanduser("~"), ".gnoc")
    raw = paths.read_json(os.path.join(home, "permissions.json"), {}) or {}
    out = {"allow": [], "deny": [], "file": os.path.join(home, "permissions.json")}
    if isinstance(raw, dict):
        for kind in ("allow", "deny"):
            for e in raw.get(kind) or []:
                if isinstance(e, str):
                    e = {"rule": e, "repo": None}
                if isinstance(e, dict) and isinstance(e.get("rule"), str) and len(e["rule"]) <= 500:
                    repo = e.get("repo") if isinstance(e.get("repo"), str) else None
                    out[kind].append({"rule": e["rule"], "repo": repo})
    return out
