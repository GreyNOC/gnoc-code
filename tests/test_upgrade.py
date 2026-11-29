"""An upgrade while gnoc code is running. On a real PC the 0.1.1 server kept serving after 0.1.2 was installed, and
the next install would have deleted its files under it. The newer `gnoc-code url` replaces an older server only
while it is idle; a turn in progress keeps it."""
import os
import shutil
import subprocess
import time
import unittest

from helpers import ROOT, FakeModel, Server, copy_as_version, have_gnoc_chat


def url_no_start(srv):
    return subprocess.run([os.path.join(ROOT, "gnoc-code"), "url", "--no-start"], env=srv.env, cwd=srv.tmp,
                          capture_output=True, text=True, timeout=60)


@unittest.skipUnless(have_gnoc_chat(), "gnoc chat source not found (set GNOC_CHAT_APP)")
class Upgrade(unittest.TestCase):
    def setUp(self):
        self.old = copy_as_version("0.0.1")
        self.model = FakeModel()
        self.srv = Server(engine=True, model=self.model, root=self.old)
        self.srv.login()

    def tearDown(self):
        self.srv.cleanup()
        self.model.stop()
        shutil.rmtree(os.path.dirname(self.old), ignore_errors=True)

    def test_health_says_version_and_busy(self):
        r, payload = self.srv.raw("GET", "/api/health")
        self.assertIn(b'"version": "0.0.1"', payload)
        self.assertIn(b'"busy": false', payload)

    def test_an_idle_older_server_is_replaced(self):
        p = url_no_start(self.srv)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)   # no server now: the launcher starts this version
        self.assertNotIn("#t=", p.stdout)
        self.srv.proc.wait(15)
        self.assertFalse(os.path.exists(os.path.join(self.srv.data, "server.json")))

    def test_a_busy_older_server_is_kept(self):
        repo = os.path.join(self.srv.home, "proj")
        os.makedirs(repo)
        status, s = self.srv.api("POST", "/api/sessions", {"repo": repo})
        self.assertEqual(status, 201, s)
        self.srv.api("POST", f"/api/sessions/{s['id']}/message", {"text": "please answer slowly"})
        self.srv.events(s["id"], lambda e: any(x["t"] == "turn_start" for x in e), timeout=60)
        deadline = time.time() + 20
        while b'"busy": true' not in self.srv.raw("GET", "/api/health")[1] and time.time() < deadline:
            time.sleep(0.2)
        p = url_no_start(self.srv)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"127.0.0.1:{self.srv.port}/#t=", p.stdout)
        self.assertIsNone(self.srv.proc.poll(), "a server in the middle of a turn was stopped")
        self.srv.api("POST", f"/api/sessions/{s['id']}/interrupt")


if __name__ == "__main__":
    unittest.main()
