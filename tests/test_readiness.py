"""The production-readiness pass on 0.5.0 (ci/PRODUCTION-READINESS.md). Each test pins one finding and fails on the
code as it was before its fix."""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from helpers import GNOC_CHAT, ROOT, Server, have_gnoc_chat

sys.path.insert(0, ROOT)
from gnoccode import gitsafe, sessions, worker  # noqa: E402

ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "t",
      "GIT_COMMITTER_EMAIL": "t@example.test"}
GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", **ID}


def git(repo, *args, check=True):
    return subprocess.run(["git", "-C", repo, "-c", "init.defaultBranch=main", *args], check=check,
                          env=dict(os.environ, **GIT_ENV), capture_output=True, text=True).stdout


def write(path, text):
    with open(path, "w") as fh:
        fh.write(text)


class GitData(unittest.TestCase):
    """R-01: a Keep or a Commit must never write into a repository other than the folder's own .git."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gnoc-code-ready-")
        self.env = mock.patch.dict(os.environ, GIT_ENV)
        self.env.start()
        self.other = os.path.join(self.tmp, "other")
        os.mkdir(self.other)
        git(self.other, "init", "-q")
        write(os.path.join(self.other, "o.txt"), "o\n")
        git(self.other, "add", "o.txt")
        git(self.other, "commit", "-qm", "other first")
        self.proj = os.path.join(self.tmp, "proj")
        os.mkdir(self.proj)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check_refused(self):
        write(os.path.join(self.proj, "planted.txt"), "planted\n")
        r = gitsafe.review(self.proj)
        self.assertFalse(r["editable"], r)
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.commit(self.proj, "planted commit", everything=True)
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.act(self.proj, "keep", "planted.txt")
        self.assertEqual(git(self.other, "log", "--format=%s"), "other first\n", "the other repository was written")
        self.assertEqual(git(self.other, "diff", "--cached", "--name-only"), "", "the other index was changed")

    def test_a_dot_git_file_that_points_at_another_repository(self):
        write(os.path.join(self.proj, ".git"), f"gitdir: {self.other}/.git\n")
        self.check_refused()

    def test_a_dot_git_link_to_another_repository(self):
        os.symlink(os.path.join(self.other, ".git"), os.path.join(self.proj, ".git"))
        self.check_refused()

    def test_a_commondir_that_names_another_repository(self):
        git(self.proj, "init", "-q")
        write(os.path.join(self.proj, ".git", "commondir"), f"{self.other}/.git\n")
        self.check_refused()

    def test_the_folders_own_repository_is_still_editable(self):
        git(self.proj, "init", "-q")
        write(os.path.join(self.proj, "a.txt"), "a\n")
        self.assertTrue(gitsafe.review(self.proj)["editable"])
        self.assertEqual(gitsafe.commit(self.proj, "first", everything=True)["subject"], "first")


class Conflicts(unittest.TestCase):
    """R-09: "resolve it, then keep it" was impossible: git lists a file as conflicted until it is staged, and every
    Keep of a conflicted file was refused."""

    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="gnoc-code-merge-")
        self.env = mock.patch.dict(os.environ, GIT_ENV)
        self.env.start()
        git(self.repo, "init", "-q")
        write(os.path.join(self.repo, "c.txt"), "base\n")
        git(self.repo, "add", "c.txt")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "checkout", "-qb", "side")
        write(os.path.join(self.repo, "c.txt"), "side\n")
        git(self.repo, "commit", "-qam", "side")
        git(self.repo, "checkout", "-q", "main")
        write(os.path.join(self.repo, "c.txt"), "main\n")
        git(self.repo, "commit", "-qam", "main")
        git(self.repo, "merge", "side", check=False)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.repo, ignore_errors=True)

    def test_a_file_with_markers_is_refused_and_a_resolved_one_is_kept_and_committed(self):
        self.assertTrue(gitsafe.review(self.repo)["files"][0]["conflict"])
        with self.assertRaisesRegex(gitsafe.ReviewError, "conflict markers"):
            gitsafe.act(self.repo, "keep", "c.txt")
        for action in ("undo", "unkeep"):
            with self.assertRaisesRegex(gitsafe.ReviewError, "merge conflict"):
                gitsafe.act(self.repo, action, "c.txt")
        write(os.path.join(self.repo, "c.txt"), "both\n")
        gitsafe.act(self.repo, "keep", "c.txt")
        self.assertFalse(any(f["conflict"] for f in gitsafe.review(self.repo)["files"]))
        gitsafe.commit(self.repo, "merge side")
        self.assertEqual(len(git(self.repo, "log", "-1", "--format=%P").split()), 2, "not a merge commit")


class Inputs(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="gnoc-code-input-")
        self.env = mock.patch.dict(os.environ, GIT_ENV)
        self.env.start()
        git(self.repo, "init", "-q")

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.repo, ignore_errors=True)

    def test_a_commit_message_that_is_not_text_is_refused_in_words(self):
        """R-10: half of a character pair (JSON's "\\ud800") reached git's stdin and came back as a 500 that named
        Python's UnicodeEncodeError."""
        write(os.path.join(self.repo, "a.txt"), "a\n")
        with self.assertRaisesRegex(gitsafe.ReviewError, "not valid text"):
            gitsafe.commit(self.repo, "a\ud800b", everything=True)

    def test_a_pipe_swapped_in_for_a_new_file_does_not_hang_the_review(self):
        """R-12: the preview of a new file opened it blocking; a named pipe put in its place waits for a writer
        forever, and the request with it."""
        os.mkfifo(os.path.join(self.repo, "pipe"))
        done = []
        t = threading.Thread(target=lambda: done.append(gitsafe._preview(self.repo, "pipe")), daemon=True)
        t.start()
        t.join(5)
        self.assertTrue(done, "the preview waited on a pipe")
        self.assertEqual(done[0]["note"], "not a regular file")

    def test_a_session_name_keeps_no_invisible_or_reordering_characters(self):
        """R-03: a session name is drawn in the sidebar, search results and the Archive question."""
        got = sessions.clean_title("rm‮ txt.exe​ \ud800ok\x07")
        for ch in ("‮", "​", "\ud800", "\x07"):
            self.assertNotIn(ch, got)
        self.assertEqual(got, "rm txt.exe ok")


class Approvals(unittest.TestCase):
    def test_the_window_gets_the_whole_question_or_is_told_it_was_cut(self):
        """R-02: gnoc chat cuts a question to the approver's detail_limit and says so; the worker left the phone's
        1500 in place and then cut at 1500 again itself, dropping gnoc chat's own TRUNCATED line."""
        got = []

        class Pipe:
            def emit(self, kind, **fields):
                got.append(dict(fields, t=kind))

        sess = worker.Session.__new__(worker.Session)
        sess.pipe, sess.mode, sess.box, sess.pending = Pipe(), "ask", threading.local(), {}
        sess.plock = threading.Lock()
        self.assertGreaterEqual(getattr(sess.approver, "detail_limit", 0), 20_000)
        self.assertGreaterEqual(getattr(sess.approver, "preview_rows", 0), 400)
        long = "echo " + "A" * 3000 + " ; rm -f precious.txt"
        with mock.patch.object(worker, "APPROVAL_TIMEOUT_S", 0.01):
            self.assertIs(sess.approver("bash", long), False)
            self.assertEqual(next(e for e in got if e["t"] == "approval")["detail"], long)
            got.clear()
            sess.approver("bash", "x" * 50_000)
        shown = next(e for e in got if e["t"] == "approval")["detail"]
        self.assertIn("[TRUNCATED", shown)


class ServerGates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server()
        cls.srv.login()
        cls.repo = tempfile.mkdtemp(dir=cls.srv.home)
        cls.sid = cls.srv.api("POST", "/api/sessions", {"repo": cls.repo})[1]["id"]

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()

    def test_reads_from_another_site_are_refused(self):
        """R-05: every port on 127.0.0.1 is the same site, so a page on any other local server sent the Strict
        cookie, and every /api read answered it (the model picker's read starts a worker)."""
        sid = self.sid
        reads = ["/api/state", "/api/settings", "/api/browse?path=/", "/api/folder?path=x", "/api/search?q=x",
                 f"/api/sessions/{sid}/changes", f"/api/sessions/{sid}/review", f"/api/sessions/{sid}/models",
                 f"/api/sessions/{sid}/events", "/api/health"]
        bad = ({"Origin": "http://127.0.0.1:1"}, {"Origin": "null"}, {"Sec-Fetch-Site": "same-site"},
               {"Sec-Fetch-Site": "cross-site"})
        for path in reads:
            for extra in bad:
                r, _ = self.srv.raw("GET", path, headers={"Cookie": self.srv.cookie, **extra})
                self.assertEqual(r.status, 403, (path, extra))
        # the window's own reads, and the launcher's health check (no headers at all), still answer
        for extra in ({}, {"Sec-Fetch-Site": "same-origin"}, {"Origin": self.srv.origin}):
            r, _ = self.srv.raw("GET", "/api/state", headers={"Cookie": self.srv.cookie, **extra})
            self.assertEqual(r.status, 200, extra)
        self.assertEqual(self.srv.raw("GET", "/api/health")[0].status, 200)

    def test_unknown_methods_are_answered_with_the_security_headers(self):
        """R-11: HEAD, TRACE and made-up methods got the standard library's HTML error page, without the CSP."""
        for method in ("HEAD", "TRACE", "BREW"):
            r, body = self.srv.raw(method, "/api/state", headers={"Cookie": self.srv.cookie})
            self.assertGreaterEqual(r.status, 400, method)
            self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy") or "", method)
            self.assertEqual(r.getheader("Content-Type"), "application/json; charset=utf-8", method)
            if method != "HEAD":
                self.assertIn("error", json.loads(body))

    def test_a_commit_message_that_is_not_text_is_a_sentence_not_a_500(self):
        git(self.repo, "init", "-q")
        write(os.path.join(self.repo, "a.txt"), "a\n")
        status, got = self.srv.api("POST", f"/api/sessions/{self.sid}/commit", b'{"message":"a\\ud800b","all":true}')
        self.assertEqual(status, 409, got)
        self.assertNotIn("Error", got["error"])


class TakenPort(unittest.TestCase):
    def test_a_taken_port_is_a_sentence_not_a_traceback(self):
        """R-06: serve --port N on a port another program holds ended in an OSError traceback."""
        tmp = tempfile.mkdtemp(prefix="gnoc-code-port-")
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                s.listen()
                port = s.getsockname()[1]
                env = dict(os.environ, HOME=tmp, GNOC_CODE_HOME=os.path.join(tmp, "data"))
                r = subprocess.run([os.path.join(ROOT, "gnoc-code"), "serve", "--no-open", "--port", str(port)],
                                   env=env, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn(f"could not listen on 127.0.0.1:{port}", r.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class CheckScript(unittest.TestCase):
    def test_the_ci_script_never_builds_into_the_repositorys_dist(self):
        """R-15: ci/check.sh ran build.py with no GNOC_CODE_DIST, and build.py starts by deleting dist/, which on a
        maintainer's machine holds the signed release."""
        with open(os.path.join(ROOT, "ci", "check.sh")) as fh:
            lines = [ln.strip() for ln in fh if "python3 build.py" in ln and not ln.lstrip().startswith("#")]
        self.assertTrue(lines)
        for ln in lines:
            self.assertIn("GNOC_CODE_DIST=", ln.split("python3")[0], ln)


@unittest.skipUnless(have_gnoc_chat(), "gnoc chat source not found (set GNOC_CHAT_APP)")
class SlowModelList(unittest.TestCase):
    def test_a_model_list_that_is_waiting_holds_up_nothing_else(self):
        """R-08: the picker's read waits up to 25 s on the worker. It must hold only its own request: the server
        answers others at once, and the worker it started goes when the server does."""
        srv = Server(engine=True)
        sleepy = os.path.join(srv.tmp, "python-that-never-answers")
        mark = f"sleep 3{os.getpid() % 1000}.{int(time.time()) % 1000}"     # what the process list will show
        write(sleepy, f"#!/bin/sh\nexec {mark}\n")
        os.chmod(sleepy, 0o755)
        with open(os.path.join(srv.data, "setup.json"), "w") as fh:
            with open(os.path.join(ROOT, "VERSION")) as vf:
                json.dump({"v": 1, "app": GNOC_CHAT, "python": sleepy, "gnoc_code_version": vf.read().strip()}, fh)
        try:
            srv.login()
            repo = tempfile.mkdtemp(dir=srv.home)
            sid = srv.api("POST", "/api/sessions", {"repo": repo})[1]["id"]
            slow = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=40)
            slow.request("GET", f"/api/sessions/{sid}/models",
                         headers={"Host": f"127.0.0.1:{srv.port}", "Cookie": srv.cookie})
            time.sleep(1.0)
            t0 = time.time()
            self.assertEqual(srv.api("GET", "/api/state")[0], 200)
            self.assertEqual(srv.api("POST", f"/api/sessions/{sid}/rename", {"title": "still here"})[0], 200)
            self.assertLess(time.time() - t0, 3, "a waiting model list held up other requests")
            pids = subprocess.run(["pgrep", "-fx", mark], capture_output=True, text=True).stdout.split()
            self.assertTrue(pids, "the picker did not start the worker")
            slow.close()
        finally:
            srv.cleanup()
        for _ in range(50):
            if not subprocess.run(["pgrep", "-fx", mark], capture_output=True).stdout:
                break
            time.sleep(0.2)
        self.assertEqual(subprocess.run(["pgrep", "-fx", mark], capture_output=True, text=True).stdout, "",
                         "the worker outlived the server")


@unittest.skipUnless(have_gnoc_chat(), "gnoc chat source not found (set GNOC_CHAT_APP)")
class LeftRunning(unittest.TestCase):
    """R-16: a tool's shell runs in a session of its own, so `server &` left the worker's process group and outlived
    an archived session, a server that exited and a server that was killed."""

    def start_sleeper(self, srv, sid, tag, after=0):
        srv.api("POST", f"/api/sessions/{sid}/message", {"text": f"please start a sleeper {tag}"})
        evs = srv.events(sid, lambda e: any(x["t"] == "approval" for x in e), timeout=90, after=after)
        ask = next(x for x in evs if x["t"] == "approval")
        srv.api("POST", f"/api/sessions/{sid}/approve", {"id": ask["id"], "yes": True})
        evs = srv.events(sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=90, after=ask["seq"])
        self.assertTrue(self.alive(tag), "the sleeper did not start")
        return evs[-1]["seq"]

    @staticmethod
    def last_seq(srv, sid):
        with open(os.path.join(srv.data, "sessions", sid, "events.jsonl")) as fh:
            return max(json.loads(line)["seq"] for line in fh)

    @staticmethod
    def alive(tag):
        return subprocess.run(["pgrep", "-fx", f"sleep {tag}"], capture_output=True).returncode == 0

    def gone(self, tag, why):
        for _ in range(100):
            if not self.alive(tag):
                return
            time.sleep(0.2)
        subprocess.run(["pkill", "-fx", f"sleep {tag}"])
        self.fail(f"a background process outlived {why}")

    def test_what_a_tool_left_running_ends_with_the_session_and_with_the_server(self):
        from helpers import FakeModel
        model = FakeModel()
        srv = Server(engine=True, model=model)
        base = f"3{os.getpid() % 100}.{int(time.time()) % 10000}"
        try:
            srv.login()
            repo = tempfile.mkdtemp(dir=srv.home)
            subprocess.run(["git", "init", "-q", repo], check=True)
            sid = srv.api("POST", "/api/sessions", {"repo": repo})[1]["id"]
            self.start_sleeper(srv, sid, base + "1")
            self.assertEqual(srv.api("POST", f"/api/sessions/{sid}/archive")[0], 200)
            self.gone(base + "1", "its archived session")
            sid = srv.api("POST", "/api/sessions", {"repo": repo})[1]["id"]
            self.start_sleeper(srv, sid, base + "2")
            srv.stop()                                          # SIGTERM: the server's own exit
            self.gone(base + "2", "the server's exit")
            srv.start()
            srv.login()
            last = self.start_sleeper(srv, sid, base + "3", after=self.last_seq(srv, sid))
            self.assertGreater(last, 0)
            srv.proc.kill()                                     # the server is killed: the worker sees its pipe close
            srv.proc.wait(15)
            self.gone(base + "3", "a server that was killed")
        finally:
            srv.cleanup()
            model.stop()


if __name__ == "__main__":
    unittest.main()
