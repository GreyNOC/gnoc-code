"""gnoc code's local server: the GUI's files, a small JSON API and a server-sent event stream.

Threat model, briefly (SECURITY.md has the long form). The server listens on 127.0.0.1 only. Anything else on
this machine can reach that port: another local user, a web page in any browser tab, a container. So:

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
import socketserver
import subprocess
import threading
import time
import urllib.parse

from . import paths
from .sessions import ID_RE, MissingFolder, NotFoundError, SessionError, browse, places, plan_folder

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


def git_changes(repo):
    """The session folder's changes against HEAD, read-only. A repo is untrusted input: its config can name
    an fsmonitor or a hook that runs a program, and a diff driver or textconv that runs another. All four are
    switched off on the command line, which outranks the repo's own config."""
    base = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "diff.external=",
            "--no-optional-locks", "-C", repo]

    def run(*args):
        try:
            p = subprocess.run(base + list(args), capture_output=True, timeout=GIT_TIMEOUT_S,
                               env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0"))
        except (OSError, subprocess.TimeoutExpired):
            return None
        if p.returncode != 0:
            return None
        return p.stdout[:GIT_OUT_MAX].decode("utf-8", "replace")

    inside = run("rev-parse", "--is-inside-work-tree")
    if not inside or inside.strip() != "true":
        return {"git": False, "files": [], "diff": ""}
    branch = (run("rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    status = run("status", "--porcelain=v1", "-z", "--untracked-files=all") or ""
    files = []
    for entry in status.split("\0"):
        if len(entry) > 3:
            files.append({"state": entry[:2], "path": entry[3:]})
    diff = run("diff", "HEAD", "--no-color", "--no-ext-diff", "--no-textconv", "-M", "--stat", "-p") or ""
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
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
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
            super().handle()
        except (ConnectionError, TimeoutError, OSError):
            pass
        finally:
            self.app.conns.release()

    # ------------------------------------------------------------------ GET
    def do_GET(self):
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
                                    "home": os.path.expanduser("~"), "downloads": paths.downloads_dir(wait=False)})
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
        m = re.fullmatch(r"/api/sessions/([0-9a-f]{16})/(events|changes)", url.path)
        if not m:
            return self._fail(404, "not found")
        try:
            sess = self.app.sup.get(m.group(1))
        except SessionError as e:
            return self._fail(404, str(e))
        if m.group(2) == "changes":
            return self._json(200, git_changes(sess.meta["repo"]))
        q = urllib.parse.parse_qs(url.query)
        try:
            after = max(0, int((q.get("after") or ["0"])[0]))
        except ValueError:
            after = 0
        last = self.headers.get("Last-Event-ID")
        if last and last.isdigit():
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
                    self.wfile.write(f"id: {after}\ndata: {data}\n\n".encode())
                self.wfile.flush()
                self.app.last_seen = time.time()
        except (ConnectionError, TimeoutError, OSError):
            pass
        finally:
            with self.app.lock:
                self.app.streams -= 1
            self.app.last_seen = time.time()

    # ------------------------------------------------------------------ POST
    def do_POST(self):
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
