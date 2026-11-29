"""Shared test plumbing: a real gnoc-code server in a throwaway home, and a client that sets headers exactly."""
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GNOC_CHAT = os.environ.get("GNOC_CHAT_APP") or os.path.join(os.path.dirname(ROOT), "greynoc", "gnoc-chat")


def have_gnoc_chat():
    return os.path.isfile(os.path.join(GNOC_CHAT, "scripts", "gnoc_agent.py"))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeModel:
    def __init__(self):
        self.port = free_port()
        self.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "fake_ollama.py"), str(self.port)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("fake model did not start")

    def stop(self):
        self.proc.kill()
        self.proc.wait()


class Server:
    """gnoc-code serve in its own HOME. With engine=True it is set up against the gnoc chat source tree and the
    system Python (which has gnoc chat's requirements in CI), and talks to a FakeModel."""

    def __init__(self, engine=False, model=None, home=None, root=ROOT):
        self.root = root      # which gnoc code to run: a copy with another VERSION stands in for an older install
        self.tmp = home or tempfile.mkdtemp(prefix="gnoc-code-test-")
        self.home = os.path.join(self.tmp, "home")
        self.data = os.path.join(self.tmp, "data")
        self.ws = os.path.join(self.tmp, "ws")
        for d in (self.home, self.data, self.ws):
            os.makedirs(d, exist_ok=True)
        self.downloads = os.path.join(self.tmp, "Downloads")   # never a real Downloads folder
        os.makedirs(self.downloads, exist_ok=True)
        self.env = dict(os.environ, HOME=self.home, GNOC_CODE_HOME=self.data, GNOC_WORKSPACE=self.ws,
                        GNOC_HOME=self.ws, GNOC_NO_UPDATE_CHECK="1", GNOC_CODE_DOWNLOADS=self.downloads)
        self.env.pop("PYTHONPATH", None)
        if engine:
            with open(os.path.join(self.data, "setup.json"), "w") as fh:
                json.dump({"v": 1, "gnoc_code_version": open(os.path.join(ROOT, "VERSION")).read().strip(),
                           "app": GNOC_CHAT, "python": sys.executable}, fh)
        if model:
            self.env.update(GNOC_LOCAL_OLLAMA=f"127.0.0.1:{model.port}", GNOC_DEFAULT_MODEL="fake:latest")
        self.start()

    def start(self):
        self.proc = subprocess.Popen([os.path.join(self.root, "gnoc-code"), "serve", "--no-open", "--print-url"],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env, cwd=self.tmp)
        line = self.proc.stdout.readline().decode().strip()
        m = re.match(r"^http://127\.0\.0\.1:(\d+)/#t=([A-Za-z0-9_-]+)$", line)
        if not m:
            raise RuntimeError(f"server did not print its URL: {line!r}")
        self.port, self.token = int(m.group(1)), m.group(2)
        self.origin = f"http://127.0.0.1:{self.port}"

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def cleanup(self):
        self.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ requests
    def raw(self, method, path, body=None, headers=None, conn=None):
        c = conn or http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        payload = r.read()
        if conn is None:
            c.close()
        return r, payload

    def write_headers(self, extra=None):
        h = {"Origin": self.origin, "X-Gnoc-Code": "1", "Content-Type": "application/json"}
        h.update(extra or {})
        return h

    def login(self):
        r, _ = self.raw("POST", "/api/auth", b"{}", self.write_headers({"Authorization": f"Bearer {self.token}"}))
        assert r.status == 200, r.status
        cookie = r.getheader("Set-Cookie")
        self.cookie = cookie.split(";")[0]
        return cookie

    def api(self, method, path, body=None):
        h = self.write_headers({"Cookie": self.cookie})
        r, payload = self.raw(method, path, b"{}" if body is None and method == "POST" else body, h)
        try:
            return r.status, json.loads(payload or b"{}")
        except ValueError:
            return r.status, {}

    def events(self, sid, until, timeout=45, after=0):
        """Read the session's event stream until `until(events)` is true."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        c.request("GET", f"/api/sessions/{sid}/events?after={after}",
                  headers={"Host": f"127.0.0.1:{self.port}", "Cookie": self.cookie})
        r = c.getresponse()
        assert r.status == 200, r.status
        events, deadline = [], time.time() + timeout
        try:
            while time.time() < deadline:
                line = r.fp.readline()
                if not line:
                    break
                if line.startswith(b"data: "):
                    events.append(json.loads(line[6:]))
                    if until(events):
                        return events
        finally:
            c.close()
        raise AssertionError(f"events never matched; got {[e.get('t') for e in events]}")


def copy_as_version(version):
    """A copy of this gnoc code whose VERSION says `version`: what an older install left running looks like."""
    dest = os.path.join(tempfile.mkdtemp(prefix="gnoc-code-old-"), "app")
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns("dist", "tests", ".git", "__pycache__", "*cache*"))
    with open(os.path.join(dest, "VERSION"), "w") as fh:
        fh.write(version + "\n")
    return dest
