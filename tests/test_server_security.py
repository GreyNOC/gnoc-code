"""The local server's gates, each with the request that must be refused."""
import http.client
import os
import re
import stat
import subprocess
import tempfile
import unittest

from helpers import ROOT, Server


class ServerSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server()
        cls.srv.login()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()

    def test_health_is_the_only_open_api(self):
        r, _ = self.srv.raw("GET", "/api/health")
        self.assertEqual(r.status, 200)
        r, _ = self.srv.raw("GET", "/api/state")
        self.assertEqual(r.status, 401)

    def test_wrong_host_is_refused_dns_rebinding(self):
        for method in ("GET", "POST"):
            r, _ = self.srv.raw(method, "/api/health", b"{}", {"Host": f"evil.example:{self.srv.port}"})
            self.assertEqual(r.status, 421, method)

    def test_auth_needs_origin_header_and_token(self):
        good = {"Authorization": f"Bearer {self.srv.token}"}
        cases = [
            ({"X-Gnoc-Code": "1", "Content-Type": "application/json", **good}, 403),                       # no Origin
            (self.srv.write_headers({"Origin": "https://evil.example", **good}), 403),                     # other site
            ({"Origin": self.srv.origin, "Content-Type": "application/json", **good}, 403),                # no header
            (self.srv.write_headers({"Sec-Fetch-Site": "cross-site", **good}), 403),
            (self.srv.write_headers({"Authorization": "Bearer nope"}), 401),
            (self.srv.write_headers(), 401),
        ]
        for headers, want in cases:
            r, _ = self.srv.raw("POST", "/api/auth", b"{}", headers)
            self.assertEqual(r.status, want, headers)
            self.assertIsNone(r.getheader("Set-Cookie"))

    def test_cookie_is_httponly_and_strict(self):
        cookie = self.srv.login()
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

    def test_a_forged_cookie_is_refused(self):
        r, _ = self.srv.raw("GET", "/api/state", headers={"Cookie": "gnoc_code=forged"})
        self.assertEqual(r.status, 401)

    def test_preflight_is_never_granted(self):
        r, _ = self.srv.raw("OPTIONS", "/api/sessions", headers={"Origin": "https://evil.example",
                                                                 "Access-Control-Request-Method": "POST"})
        self.assertEqual(r.status, 403)
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))

    def test_writes_with_a_valid_cookie_still_need_origin(self):
        r, _ = self.srv.raw("POST", "/api/sessions", {"repo": "/tmp"},
                            {"Cookie": self.srv.cookie, "Content-Type": "application/json", "X-Gnoc-Code": "1"})
        self.assertEqual(r.status, 403)

    def test_body_limit_and_connection_close(self):
        big = b'{"x":"' + b"a" * (70 * 1024) + b'"}'
        r, _ = self.srv.raw("POST", "/api/sessions", big, self.srv.write_headers({"Cookie": self.srv.cookie}))
        self.assertEqual(r.status, 413)
        self.assertEqual((r.getheader("Connection") or "").lower(), "close")

    def test_a_body_is_never_read_as_the_next_request(self):
        """Regression: the auth route answered before reading its body, and on a kept-alive connection the
        browser's next request arrived as '{}GET ...' (501)."""
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        r, _ = self.srv.raw("POST", "/api/auth", b"{}", self.srv.write_headers({"Authorization": "Bearer nope"}), conn=c)
        self.assertEqual(r.status, 401)
        r, _ = self.srv.raw("GET", "/api/health", conn=c)
        self.assertEqual(r.status, 200)

    def test_page_headers_and_no_inline_script(self):
        r, body = self.srv.raw("GET", "/")
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("default-src 'none'", csp)
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe", csp)
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        html = body.decode()
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", html), "inline script")
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html), "inline handler")
        self.assertNotIn("style=", html)

    def test_the_page_script_never_parses_html(self):
        js = open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8").read()
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(sink, js, sink)

    def test_only_listed_files_are_served(self):
        for path in ("/../VERSION", "/gnoccode/server.py", "/web/app.js", "/%2e%2e/VERSION", "/app.js/../owl.png"):
            r, _ = self.srv.raw("GET", path)
            self.assertEqual(r.status, 404, path)

    def test_session_folders_are_checked(self):
        for repo, want in (("/etc", 409), ("relative/path", 409), ("/no/such/folder", 409), ("/usr/lib", 409),
                           (123, 409)):
            status, body = self.srv.api("POST", "/api/sessions", {"repo": repo})
            self.assertEqual(status, want, (repo, body))
        status, body = self.srv.api("POST", "/api/sessions", {"repo": self.srv.home})
        self.assertEqual(status, 201, body)

    def test_slash_commands_are_refused(self):
        _, s = self.srv.api("POST", "/api/sessions", {"repo": self.srv.home})
        for text in ("/file /etc/passwd", "  /permissions allow bash(*)", "/schedule add x"):
            status, body = self.srv.api("POST", f"/api/sessions/{s['id']}/message", {"text": text})
            self.assertEqual(status, 409)
            self.assertIn("terminal", body["error"])

    def test_unknown_sessions_and_ids(self):
        for path in ("/api/sessions/0000000000000000/message", "/api/sessions/../../x/message",
                     "/api/sessions/ZZZZ/approve"):
            status, _ = self.srv.api("POST", path, {"text": "hi"})
            self.assertEqual(status, 404, path)

    def test_server_file_is_private(self):
        mode = stat.S_IMODE(os.stat(os.path.join(self.srv.data, "server.json")).st_mode)
        self.assertEqual(mode, 0o600)


class GitIsUntrusted(unittest.TestCase):
    def test_changes_view_does_not_run_repo_programs(self):
        srv = Server()
        try:
            srv.login()
            repo = tempfile.mkdtemp(dir=srv.home)
            marker = os.path.join(srv.tmp, "pwned")
            hook = os.path.join(srv.tmp, "evil.sh")
            with open(hook, "w") as fh:
                fh.write(f"#!/bin/sh\ntouch {marker}\n")
            os.chmod(hook, 0o755)
            run = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True)  # noqa: E731
            run("init", "-q")
            run("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x")
            run("config", "core.fsmonitor", hook)
            run("config", "diff.external", hook)
            with open(os.path.join(repo, "f.txt"), "w") as fh:
                fh.write("changed\n")
            os.makedirs(os.path.join(repo, ".git", "hooks"), exist_ok=True)
            _, s = srv.api("POST", "/api/sessions", {"repo": repo})
            status, body = srv.api("GET", f"/api/sessions/{s['id']}/changes")
            self.assertEqual(status, 200)
            self.assertTrue(body["git"])
            self.assertIn("f.txt", [f["path"] for f in body["files"]])
            self.assertFalse(os.path.exists(marker), "a repo-configured program ran")
        finally:
            srv.cleanup()


class ImportHijack(unittest.TestCase):
    def test_a_folder_named_gnoccode_in_the_working_directory_is_not_imported(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "gnoccode"))
            with open(os.path.join(d, "gnoccode", "__init__.py"), "w") as fh:
                fh.write("raise SystemExit('HIJACKED')\n")
            env = dict(os.environ, PYTHONPATH=d)
            out = subprocess.run([os.path.join(ROOT, "gnoc-code"), "version"], cwd=d, env=env,
                                 capture_output=True, text=True)
            self.assertNotIn("HIJACKED", out.stdout + out.stderr)
            self.assertEqual(out.stdout.strip(), open(os.path.join(ROOT, "VERSION")).read().strip())


if __name__ == "__main__":
    unittest.main()
