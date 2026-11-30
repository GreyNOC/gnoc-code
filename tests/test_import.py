"""Importing files into a session: the + link's upload. A real server, no engine."""
import http.client
import os
import tempfile
import unittest
import urllib.parse

from helpers import Server


class Import(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server()
        cls.srv.login()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()

    def setUp(self):
        self.repo = tempfile.mkdtemp(dir=self.srv.home)
        status, s = self.srv.api("POST", "/api/sessions", {"repo": self.repo})
        self.assertEqual(status, 201, s)
        self.sid = s["id"]

    def put(self, name, data, headers=None, length=None, sid=None):
        h = {"Host": f"127.0.0.1:{self.srv.port}", "Origin": self.srv.origin, "X-Gnoc-Code": "1",
             "Cookie": self.srv.cookie, "Content-Type": "application/octet-stream"}
        if headers is not None:
            h = headers
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        try:
            c.putrequest("POST", f"/api/sessions/{sid or self.sid}/files?name={urllib.parse.quote(name)}",
                         skip_host=True, skip_accept_encoding=True)
            for k, v in h.items():
                c.putheader(k, v)
            c.putheader("Content-Length", str(len(data) if length is None else length))
            c.endheaders()
            try:
                c.send(data)
            except OSError:
                pass                      # the server refused and hung up before the body: that is the point
            r = c.getresponse()
            import json
            return r.status, json.loads(r.read() or b"{}")
        finally:
            c.close()

    def test_a_file_lands_in_the_sessions_folder_byte_for_byte(self):
        data = os.urandom(300_000)
        status, body = self.put("notes.bin", data)
        self.assertEqual((status, body), (201, {"name": "notes.bin", "bytes": len(data)}))
        with open(os.path.join(self.repo, "notes.bin"), "rb") as fh:
            self.assertEqual(fh.read(), data)
        evs = self.srv.events(self.sid, lambda e: any(x["t"] == "import" for x in e), timeout=10)
        self.assertEqual(evs[-1]["name"], "notes.bin")

    def test_it_never_replaces_a_file(self):
        with open(os.path.join(self.repo, "plan.md"), "w") as fh:
            fh.write("mine\n")
        self.assertEqual(self.put("plan.md", b"theirs\n")[1]["name"], "plan (2).md")
        self.assertEqual(self.put("plan.md", b"again\n")[1]["name"], "plan (3).md")
        with open(os.path.join(self.repo, "plan.md")) as fh:
            self.assertEqual(fh.read(), "mine\n")
        # a link of that name is not followed to somewhere else
        target = os.path.join(self.srv.home, "elsewhere.txt")
        os.symlink(target, os.path.join(self.repo, "link.txt"))
        self.assertEqual(self.put("link.txt", b"x")[1]["name"], "link (2).txt")
        self.assertFalse(os.path.exists(target))

    def test_a_name_is_only_ever_a_name(self):
        for bad in ("../outside.txt", "a/b.txt", "..", "/etc/passwd", "con?.txt", ".gitattributes", ".env", "",
                    "trailing.", "x" * 300, "a\x00b"):
            status, body = self.put(bad, b"x")
            self.assertEqual(status, 409, (bad, body))
        self.assertEqual(os.listdir(self.repo), [])
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.repo), "outside.txt")))
        self.assertEqual(self.put("spaces and ünïcode.txt", b"ok")[0], 201)

    def test_too_large_is_refused_before_the_body_is_read(self):
        status, body = self.put("big.bin", b"", length=(32 << 20) + 1)
        self.assertEqual(status, 413, body)
        self.assertEqual(os.listdir(self.repo), [])

    def test_an_upload_that_stops_short_leaves_no_file(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        c.putrequest("POST", f"/api/sessions/{self.sid}/files?name=half.bin", skip_host=True)
        for k, v in {"Host": f"127.0.0.1:{self.srv.port}", "Origin": self.srv.origin, "X-Gnoc-Code": "1",
                     "Cookie": self.srv.cookie, "Content-Length": "100000"}.items():
            c.putheader(k, v)
        c.endheaders()
        c.send(b"x" * 1000)
        import time
        time.sleep(0.5)                   # the upload is under way (the server has begun to read it)
        c.sock.shutdown(1)                # ... and the browser goes away with 99,000 bytes to go
        self.assertEqual(c.getresponse().status, 400)
        c.close()
        self.assertEqual(os.listdir(self.repo), [])

    def test_it_needs_everything_a_change_needs(self):
        good = {"Host": f"127.0.0.1:{self.srv.port}", "Origin": self.srv.origin, "X-Gnoc-Code": "1",
                "Cookie": self.srv.cookie}
        for drop, want in (("Cookie", 401), ("Origin", 403), ("X-Gnoc-Code", 403)):
            h = {k: v for k, v in good.items() if k != drop}
            self.assertEqual(self.put("x.txt", b"x", headers=h)[0], want, drop)
        self.assertEqual(self.put("x.txt", b"x", headers=dict(good, Host="evil.example"))[0], 421)
        self.assertEqual(self.put("x.txt", b"x", headers=dict(good, Origin="http://evil.example"))[0], 403)
        self.assertEqual(self.put("x.txt", b"x", sid="0" * 16)[0], 404)
        self.assertEqual(os.listdir(self.repo), [])
        # and the ordinary 64 KiB cap on every other request still stands
        status, _ = self.srv.api("POST", f"/api/sessions/{self.sid}/mode", {"mode": "ask", "pad": "x" * 70000})
        self.assertEqual(status, 413)


if __name__ == "__main__":
    unittest.main()
