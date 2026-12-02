"""0.5.0: the review panel (Keep, Undo, Commit), search, rename and pin, the streamed draft and the usage meter.
The git tests run on real repositories in throwaway folders; the window's own requests go through a real server."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from helpers import ROOT, Server

sys.path.insert(0, ROOT)
from gnoccode import gitsafe, sessions, worker  # noqa: E402

ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "t",
      "GIT_COMMITTER_EMAIL": "t@example.test"}


def git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null", **ID)
    return subprocess.run(["git", "-C", repo, "-c", "init.defaultBranch=main", *args], check=True, env=env,
                          capture_output=True, text=True).stdout


def write(repo, name, text):
    path = os.path.join(repo, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def read(repo, name):
    with open(os.path.join(repo, name)) as fh:
        return fh.read()


LETTERS = "".join(f"{c}\n" for c in "abcdefghijklm")


class Review(unittest.TestCase):
    """gitsafe on a repository whose file has two separate hunks changed and one new file."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gnoc-code-review-")
        self.repo = os.path.join(self.tmp, "proj")
        os.mkdir(self.repo)
        git(self.repo, "init", "-q")
        write(self.repo, "f.txt", LETTERS)
        git(self.repo, "add", "f.txt")
        git(self.repo, "commit", "-qm", "first")
        write(self.repo, "f.txt", LETTERS.replace("b\n", "B\n").replace("l\n", "L\n"))
        write(self.repo, "new.txt", "hello\n")
        self.env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
                                                **ID})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        subprocess.run(["rm", "-rf", self.tmp])

    def file(self, review, path):
        return next(f for f in review["files"] if f["path"] == path)

    def hunks(self, path="f.txt", side="unkept"):
        return self.file(gitsafe.review(self.repo), path)[side]["hunks"]

    def staged(self):
        return git(self.repo, "diff", "--cached")

    def test_the_review_lists_each_file_hunk_by_hunk(self):
        r = gitsafe.review(self.repo)
        self.assertTrue(r["git"])
        self.assertTrue(r["editable"])
        self.assertEqual(r["branch"], "main")
        f = self.file(r, "f.txt")
        self.assertEqual(len(f["unkept"]["hunks"]), 2)
        self.assertIn("+B", f["unkept"]["hunks"][0]["lines"])
        self.assertIn("+L", f["unkept"]["hunks"][1]["lines"])
        new = self.file(r, "new.txt")
        self.assertTrue(new["untracked"])
        self.assertIn("+hello", new["unkept"]["hunks"][0]["lines"])

    def test_keep_stages_one_hunk_and_leaves_the_other(self):
        first, second = self.hunks()
        gitsafe.act(self.repo, "keep", "f.txt", first["id"])
        self.assertIn("+B", self.staged())
        self.assertNotIn("+L", self.staged())
        f = self.file(gitsafe.review(self.repo), "f.txt")
        self.assertEqual(len(f["kept"]["hunks"]), 1)
        self.assertEqual([h["id"] for h in f["unkept"]["hunks"]], [second["id"]])

    def test_undo_puts_one_hunk_back_and_leaves_the_other(self):
        first, _second = self.hunks()
        gitsafe.act(self.repo, "undo", "f.txt", first["id"])
        text = read(self.repo, "f.txt")
        self.assertIn("b\n", text)
        self.assertIn("L\n", text)

    def test_unkeep_takes_a_hunk_back_out_and_leaves_the_file(self):
        first, _ = self.hunks()
        gitsafe.act(self.repo, "keep", "f.txt", first["id"])
        kept = self.hunks(side="kept")[0]
        gitsafe.act(self.repo, "unkeep", "f.txt", kept["id"])
        self.assertEqual(self.staged(), "")
        self.assertIn("B\n", read(self.repo, "f.txt"), "unkeep changed the file itself")

    def test_a_hunk_id_from_an_older_view_finds_nothing(self):
        first, _ = self.hunks()
        write(self.repo, "f.txt", LETTERS.replace("b\n", "X\n"))
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.act(self.repo, "undo", "f.txt", first["id"])
        self.assertIn("X\n", read(self.repo, "f.txt"))
        for bad in ("zz", 7, "../" * 3):
            with self.assertRaises(gitsafe.ReviewError):
                gitsafe.act(self.repo, "keep", "f.txt", bad)

    def test_whole_file_keep_undo_and_a_new_file_deleted(self):
        gitsafe.act(self.repo, "keep", "new.txt")
        self.assertIn("new.txt", self.staged())
        gitsafe.act(self.repo, "unkeep", "new.txt")
        self.assertNotIn("new.txt", self.staged())
        gitsafe.act(self.repo, "undo", "f.txt")
        self.assertEqual(read(self.repo, "f.txt"), LETTERS)
        gitsafe.act(self.repo, "undo", "new.txt")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "new.txt")))

    def test_paths_outside_the_folder_or_inside_git_are_refused(self):
        write(self.tmp, "outside.txt", "keep me\n")
        for bad in ("../outside.txt", "/etc/passwd", os.path.join(self.tmp, "outside.txt"), ".git/config",
                    "sub/.GIT/x", "a//b", "./f.txt", "", None, 5, "f.txt\x00x", "not-changed.txt"):
            for action in ("keep", "undo", "unkeep"):
                with self.assertRaises(gitsafe.ReviewError, msg=(action, bad)):
                    gitsafe.act(self.repo, action, bad)
        self.assertEqual(read(self.tmp, "outside.txt"), "keep me\n")

    def test_a_folder_linked_to_elsewhere_is_never_written_through(self):
        outside = os.path.join(self.tmp, "elsewhere")
        os.mkdir(outside)
        write(outside, "victim.txt", "mine\n")
        os.symlink(outside, os.path.join(self.repo, "link"))
        # git lists the link itself as new; the file beyond it is not in this folder
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.act(self.repo, "undo", "link/victim.txt")
        # and Undo of the link deletes nothing: only a regular file is removed
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.act(self.repo, "undo", "link")
        self.assertEqual(read(outside, "victim.txt"), "mine\n")
        self.assertTrue(os.path.islink(os.path.join(self.repo, "link")))

    def test_a_link_swapped_in_after_the_check_is_not_followed(self):
        outside = os.path.join(self.tmp, "elsewhere")
        os.mkdir(outside)
        write(outside, "new.txt", "mine\n")
        write(self.repo, "sub/new.txt", "x\n")
        real = gitsafe._parent_inside

        def swap(folder, rel):
            real(folder, rel)       # the check passes on the real folder, then the folder becomes a link
            os.rename(os.path.join(self.repo, "sub"), os.path.join(self.tmp, "sub-moved"))
            os.symlink(outside, os.path.join(self.repo, "sub"))
        with mock.patch.object(gitsafe, "_parent_inside", swap):
            with self.assertRaises(gitsafe.ReviewError):
                gitsafe.act(self.repo, "undo", "sub/new.txt")
        self.assertEqual(read(outside, "new.txt"), "mine\n")

    def test_commit_takes_what_is_kept_and_the_message_is_never_an_option(self):
        first, _ = self.hunks()
        gitsafe.act(self.repo, "keep", "f.txt", first["id"])
        got = gitsafe.commit(self.repo, "--amend --author=x\n\nsecond line")
        self.assertEqual(got["subject"], "--amend --author=x")
        log = git(self.repo, "log", "--format=%an|%s", "-2").splitlines()
        self.assertEqual(log, ["t|--amend --author=x", "t|first"], "the message was read as options")
        self.assertIn("L\n", read(self.repo, "f.txt"), "the hunk that was not kept stays in the working tree")
        self.assertIn("+L", git(self.repo, "diff"))

    def test_commit_with_nothing_kept_says_so_and_everything_keeps_all(self):
        with self.assertRaises(gitsafe.ReviewError) as e:
            gitsafe.commit(self.repo, "msg")
        self.assertIn("Nothing is kept", str(e.exception))
        gitsafe.commit(self.repo, "all of it", everything=True)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        for bad in ("", "   \n", None, 3, "x" * (gitsafe.MESSAGE_MAX + 1), "a\x00b"):
            with self.assertRaises(gitsafe.ReviewError):
                gitsafe.commit(self.repo, bad, everything=True)

    def test_commit_runs_no_hook_no_signing_program_and_never_pushes(self):
        marker = os.path.join(self.tmp, "RAN")
        prog = os.path.join(self.tmp, "prog.sh")
        write(self.tmp, "prog.sh", f"#!/bin/sh\ntouch {marker}\nexit 1\n")
        os.chmod(prog, 0o755)
        for hook in ("pre-commit", "commit-msg", "post-commit", "prepare-commit-msg", "pre-push"):
            hp = os.path.join(self.repo, ".git", "hooks", hook)
            with open(hp, "w") as fh:
                fh.write(f"#!/bin/sh\ntouch {marker}\n")
            os.chmod(hp, 0o755)
        remote = os.path.join(self.tmp, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", remote], check=True)
        git(self.repo, "remote", "add", "origin", remote)
        for k, v in (("commit.gpgSign", "true"), ("gpg.program", prog), ("gpg.format", "openpgp"),
                     ("gc.auto", "1"), ("maintenance.auto", "true"), ("maintenance.strategy", "incremental"),
                     ("core.editor", prog), ("push.autoSetupRemote", "true")):
            git(self.repo, "config", k, v)
        gitsafe.commit(self.repo, "signed?", everything=True)
        self.assertFalse(os.path.exists(marker), "a hook, the signing program or the editor ran")
        self.assertEqual(subprocess.run(["git", "-C", remote, "rev-parse", "--verify", "-q", "main"],
                                        capture_output=True).returncode, 1, "the commit reached the remote")

    def test_a_content_filter_from_the_repo_never_runs_on_keep(self):
        marker = os.path.join(self.tmp, "RAN")
        write(self.repo, ".gitattributes", "* filter=evil\n")
        for part in ("clean", "smudge", "process"):
            git(self.repo, "config", f"filter.evil.{part}", f"sh -c 'touch {marker}; cat'")
        gitsafe.act(self.repo, "keep", "f.txt")
        gitsafe.act(self.repo, "undo", "new.txt")
        gitsafe.act(self.repo, "unkeep", "f.txt")
        gitsafe.act(self.repo, "undo", "f.txt")
        self.assertFalse(os.path.exists(marker), "the repository's filter program ran")

    def test_a_folder_inside_a_bigger_repository_is_shown_never_changed(self):
        write(self.repo, "sub/inner.txt", "one\n")
        git(self.repo, "add", "sub/inner.txt")
        git(self.repo, "commit", "-qm", "inner")
        write(self.repo, "sub/inner.txt", "two\n")
        sub = os.path.join(self.repo, "sub")
        r = gitsafe.review(sub)
        self.assertTrue(r["git"])
        self.assertFalse(r["editable"])
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.act(sub, "undo", "sub/inner.txt")
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.commit(sub, "x", everything=True)
        self.assertEqual(read(sub, "inner.txt"), "two\n")

    def test_a_worktree_set_elsewhere_by_the_repo_is_never_written(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(elsewhere)
        write(elsewhere, "f.txt", "theirs\n")
        git(self.repo, "config", "core.worktree", elsewhere)
        self.assertFalse(gitsafe.review(self.repo).get("editable"))
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.act(self.repo, "undo", "f.txt")
        self.assertEqual(read(elsewhere, "f.txt"), "theirs\n")

    def test_a_big_change_set_is_one_answer_of_bounded_size(self):
        for i in range(6):
            write(self.repo, f"big{i}.txt", "x" * 1000 + "\n")
        r = gitsafe.review(self.repo, bytes_max=2500)
        shown = [f for f in r["files"] if f.get("unkept")]
        listed = [f for f in r["files"] if f.get("listed")]
        self.assertLess(len(shown), len(r["files"]))
        self.assertEqual(len(shown) + len(listed), len(r["files"]), "a file went missing from the list")
        gitsafe.act(self.repo, "keep", listed[-1]["path"])     # a listed file can still be kept whole
        self.assertIn(listed[-1]["path"], self.staged())

    def test_a_folder_that_is_not_a_repository(self):
        plain = tempfile.mkdtemp(dir=self.tmp)
        self.assertEqual(gitsafe.review(plain), {"git": False, "files": []})
        with self.assertRaises(gitsafe.ReviewError):
            gitsafe.commit(plain, "x", everything=True)

    def test_a_repository_with_no_commit_yet(self):
        fresh = tempfile.mkdtemp(dir=self.tmp)
        git(fresh, "init", "-q")
        write(fresh, "a.txt", "one\n")
        gitsafe.act(fresh, "keep", "a.txt")
        self.assertFalse(gitsafe.review(fresh)["head"])
        gitsafe.act(fresh, "unkeep", "a.txt")
        self.assertEqual(git(fresh, "diff", "--cached"), "")
        gitsafe.commit(fresh, "first", everything=True)
        self.assertEqual(git(fresh, "log", "--format=%s"), "first\n")

    def test_a_missing_name_is_said_in_words(self):
        with mock.patch.dict(os.environ, {"HOME": self.tmp}):
            os.environ.pop("GIT_AUTHOR_NAME")
            os.environ.pop("GIT_AUTHOR_EMAIL")
            os.environ.pop("GIT_COMMITTER_NAME")
            os.environ.pop("GIT_COMMITTER_EMAIL")
            with mock.patch.object(gitsafe, "GIT_IDENTITY", ()):
                git(self.repo, "config", "user.useConfigOnly", "true")
                with self.assertRaises(gitsafe.ReviewError) as e:
                    gitsafe.commit(self.repo, "x", everything=True)
        self.assertIn("git config --global user.name", str(e.exception))


class ReviewOverHttp(unittest.TestCase):
    """The window's requests: the same gates as every other write, and the answer carries the fresh view."""

    @classmethod
    def setUpClass(cls):
        cls.srv = Server()
        cls.srv.env.update(ID)
        cls.srv.stop()
        cls.srv.start()
        cls.srv.login()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()

    def setUp(self):
        self.repo = tempfile.mkdtemp(dir=self.srv.home)
        git(self.repo, "init", "-q")
        write(self.repo, "f.txt", LETTERS)
        git(self.repo, "add", "f.txt")
        git(self.repo, "commit", "-qm", "first")
        write(self.repo, "f.txt", LETTERS.replace("b\n", "B\n").replace("l\n", "L\n"))
        _, s = self.srv.api("POST", "/api/sessions", {"repo": self.repo})
        self.sid = s["id"]

    def test_keep_a_hunk_then_commit_it(self):
        status, r = self.srv.api("GET", f"/api/sessions/{self.sid}/review")
        self.assertEqual(status, 200, r)
        self.assertNotIn("gnoc", r, "the review asked a worker that is not running")
        hid = r["files"][0]["unkept"]["hunks"][0]["id"]
        status, got = self.srv.api("POST", f"/api/sessions/{self.sid}/review",
                                   {"action": "keep", "path": "f.txt", "hunk": hid})
        self.assertEqual(status, 200, got)
        self.assertEqual(len(got["review"]["files"][0]["kept"]["hunks"]), 1)
        status, got = self.srv.api("POST", f"/api/sessions/{self.sid}/commit", {"message": "keep B"})
        self.assertEqual(status, 200, got)
        self.assertEqual(got["subject"], "keep B")
        self.assertEqual(git(self.repo, "log", "--format=%s", "-1"), "keep B\n")
        # both clicks are in the session's own log, as lines of the transcript
        kinds = [json.loads(ln)["t"] for ln in open(os.path.join(self.srv.data, "sessions", self.sid,
                                                                  "events.jsonl"))]
        self.assertEqual(kinds[-2:], ["review", "commit"])

    def test_a_refusal_is_an_answer_in_words(self):
        status, got = self.srv.api("POST", f"/api/sessions/{self.sid}/review",
                                   {"action": "undo", "path": "../../etc/passwd"})
        self.assertEqual(status, 409)
        self.assertIn("not a file in this folder", got["error"])
        status, got = self.srv.api("POST", f"/api/sessions/{self.sid}/review", {"action": "explode", "path": "f.txt"})
        self.assertEqual(status, 409)
        status, got = self.srv.api("POST", f"/api/sessions/{self.sid}/commit", {"message": "nothing kept"})
        self.assertEqual(status, 409)
        self.assertIn("Nothing is kept", got["error"])

    def test_every_new_route_needs_the_sign_in_and_the_write_checks(self):
        sid = self.sid
        for method, path, body in (("GET", f"/api/sessions/{sid}/review", None),
                                   ("GET", "/api/search?q=x", None),
                                   ("POST", f"/api/sessions/{sid}/review", {"action": "undo", "path": "f.txt"}),
                                   ("POST", f"/api/sessions/{sid}/commit", {"message": "x", "all": True}),
                                   ("POST", f"/api/sessions/{sid}/rename", {"title": "x"}),
                                   ("POST", f"/api/sessions/{sid}/pin", {"pinned": True})):
            r, _ = self.srv.raw(method, path, json.dumps(body).encode() if body else None,
                                self.srv.write_headers())                     # no cookie
            self.assertEqual(r.status, 401, path)
            if method == "POST":
                for drop in ("Origin", "X-Gnoc-Code"):
                    h = self.srv.write_headers({"Cookie": self.srv.cookie})
                    h.pop(drop)
                    r, _ = self.srv.raw(method, path, json.dumps(body).encode(), h)
                    self.assertEqual(r.status, 403, (path, drop))
                h = self.srv.write_headers({"Cookie": self.srv.cookie, "Origin": "https://evil.example"})
                r, _ = self.srv.raw(method, path, json.dumps(body).encode(), h)
                self.assertEqual(r.status, 403, path)
                r, _ = self.srv.raw(method, path, json.dumps(body).encode(),
                                    self.srv.write_headers({"Cookie": self.srv.cookie, "Host": "evil.example"}))
                self.assertEqual(r.status, 421, path)
        self.assertIn("L\n", read(self.repo, "f.txt"), "a refused request changed the file")
        self.assertEqual(git(self.repo, "log", "--format=%s"), "first\n")

    def test_rename_pin_and_search(self):
        status, got = self.srv.api("POST", f"/api/sessions/{self.sid}/rename", {"title": "  the   landing page  "})
        self.assertEqual((status, got["title"]), (200, "the landing page"))
        for bad in ("", "   ", None, 7, "x" * 1001):
            self.assertEqual(self.srv.api("POST", f"/api/sessions/{self.sid}/rename", {"title": bad})[0], 409, bad)
        self.assertEqual(self.srv.api("POST", f"/api/sessions/{self.sid}/pin", {"pinned": True})[1]["pinned"], True)
        _, state = self.srv.api("GET", "/api/state")
        self.assertEqual(state["sessions"][0]["id"], self.sid, "a pinned session comes first")
        self.assertTrue(state["sessions"][0]["pinned"])
        self.assertEqual(self.srv.api("POST", f"/api/sessions/{self.sid}/pin", {"pinned": "yes"})[1]["pinned"], False,
                         "anything but true unpins")
        _, found = self.srv.api("GET", "/api/search?q=LANDING")
        self.assertIn(self.sid, [r["id"] for r in found["results"]])
        _, none = self.srv.api("GET", "/api/search?q=" + "x" * 201)
        self.assertEqual(none["results"], [])
        self.assertIn("1 to 200", none["error"])
        # the name survives a restart, and a later message does not rename it
        index = json.load(open(os.path.join(self.srv.data, "sessions", "index.json")))
        meta = next(m for m in index["sessions"] if m["id"] == self.sid)
        self.assertEqual((meta["title"], meta["title_set"]), ("the landing page", True))


class FakeProc:
    def __init__(self):
        self.returncode, self.pid, self.sent = None, 2 ** 22 + 9, []
        self.stdin = self

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def write(self, data):
        self.sent.append(json.loads(data))

    def flush(self):
        pass


class SessionPieces(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gnoc-code-sess-")
        self.patch = mock.patch.dict(os.environ, {"GNOC_CODE_HOME": os.path.join(self.tmp, "data"),
                                                  "GNOC_CODE_DOWNLOADS": self.tmp})
        self.patch.start()
        self.sup = sessions.Supervisor(lambda: ("/nonexistent", sys.executable))
        self.repo = os.path.join(self.tmp, "proj")
        os.mkdir(self.repo)

    def tearDown(self):
        self.patch.stop()
        subprocess.run(["rm", "-rf", self.tmp])

    def session(self):
        sess = self.sup.create(self.repo)
        sess.proc = FakeProc()
        sess.ready = True
        return sess

    def test_a_draft_is_shown_never_written_and_leaves_with_the_answer(self):
        sess = self.session()
        sess._on_worker_event({"t": "turn_start", "id": "t1"})
        for i in range(50):
            sess._on_worker_event({"t": "stream", "id": "t1", "step": 0, "text": f"w{i} "})
        self.assertEqual(len([e for e in sess.events if e["t"] == "stream"]), 50)
        with open(sess.log_path) as fh:
            self.assertNotIn('"stream"', fh.read(), "a draft reached the event log on disk")
        sess._on_worker_event({"t": "answer", "id": "t1", "text": "the answer"})
        self.assertEqual([e for e in sess.events if e["t"] == "stream"], [])
        # a stopped turn with no answer: its draft goes at the end of the turn
        sess._on_worker_event({"t": "stream", "id": "t2", "step": 0, "text": "half "})
        sess._on_worker_event({"t": "turn_end", "id": "t2", "ok": False})
        self.assertEqual([e for e in sess.events if e["t"] == "stream"], [])

    def test_no_message_and_no_click_while_the_other_is_running(self):
        sess = self.session()
        sess.status = "working"
        with self.assertRaises(sessions.SessionError):
            sess.review_act("undo", "x")
        with self.assertRaises(sessions.SessionError):
            sess.review_commit("x", True)
        sess.status = "idle"
        sess.review_lock.acquire()
        try:
            with self.assertRaises(sessions.SessionError) as e:
                sess.message("hello")
            self.assertIn("being kept", str(e.exception))
        finally:
            sess.review_lock.release()

    def test_a_click_on_a_folder_that_is_not_a_repository_frees_the_lock(self):
        sess = self.session()
        with self.assertRaises(sessions.SessionError):
            sess.review_act("undo", "x")
        self.assertFalse(sess.review_lock.locked())

    def test_the_review_marks_what_gnoc_wrote_only_from_a_running_worker(self):
        sess = self.session()
        got = {}

        def answer(data):
            msg = json.loads(data)
            if msg["t"] == "gnoc_changes":
                threading.Thread(target=sess._on_worker_event, args=({"t": "gnoc_changes", "id": msg["id"],
                                 "rows": [{"path": "a.txt", "state": "new", "adds": 2, "dels": 0}]},)).start()
            got.setdefault("sent", []).append(msg)
        sess.proc.write = answer
        r = sess.review()
        self.assertEqual(r["gnoc"], [{"path": "a.txt", "state": "new", "adds": 2, "dels": 0}])
        self.assertNotIn("gnoc_changes", [e["t"] for e in sess.events])
        sess.proc = None
        self.assertNotIn("gnoc", sess.review(), "looking at the panel started a worker")

    def test_search_finds_messages_and_answers_with_the_match_marked(self):
        a, b = self.session(), self.session()
        a._append({"t": "user", "text": "please fix the login form"})
        a._append({"t": "answer", "text": "I changed " + "x" * 200 + " the Login handler"})
        a._append({"t": "progress", "text": "login in tool output is not searched"})
        b._append({"t": "user", "text": "something else"})
        found = self.sup.search("LOGIN")
        self.assertEqual([r["id"] for r in found], [a.id])
        hits = found[0]["hits"]
        self.assertEqual([h["t"] for h in hits], ["answer", "user"], "newest first, tool output left out")
        for h in hits:
            self.assertEqual(h["text"][h["at"]:h["at"] + h["len"]].lower(), "login")
        self.assertTrue(hits[0]["text"].startswith("…"))
        self.assertEqual(self.sup.search("a.b*")[:1], [], "the search is literal text, not a pattern")
        with self.assertRaises(sessions.SessionError):
            self.sup.search("   ")


class StreamedDraft(unittest.TestCase):
    """worker.Draft: the stream sink. Batched, redacted over the whole text, and never shows half a word."""

    class Pipe:
        def __init__(self, redact=lambda s: s):
            self.rows, self.redact = [], redact

        def _safe(self, v):
            return self.redact(v)

        def emit(self, kind, **f):
            self.rows.append(dict(f, t=kind))

    def draft(self, pipe):
        self.now = [0.0]
        return worker.Draft(pipe, "t1", clock=lambda: self.now[0])

    def shown(self, pipe, step=0):
        text = ""
        for r in pipe.rows:
            if r["step"] == step:
                text = r["text"] if r.get("reset") else text + r["text"]
        return text

    def test_pieces_are_batched_and_the_last_word_waits(self):
        pipe = self.Pipe()
        d = self.draft(pipe)
        for piece in ("Hel", "lo wor", "ld, how", " are"):
            d(piece)
        self.assertEqual(len(pipe.rows), 1, "one event per interval, not one per token")
        self.assertEqual(self.shown(pipe), "Hello ")
        self.now[0] = 1.0
        d(" you")
        self.assertEqual(self.shown(pipe), "Hello world, how are ")
        d.flush(final=True)
        self.assertEqual(self.shown(pipe), "Hello world, how are you")

    def test_a_secret_split_across_pieces_is_never_shown(self):
        secret = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV"
        pipe = self.Pipe(redact=lambda s: s.replace(secret, "••••"))
        d = self.draft(pipe)
        for i in range(0, len(secret), 5):
            self.now[0] += 1.0
            d(("the key is " if i == 0 else "") + secret[i:i + 5])
        d(" done")
        d.flush(final=True)
        everything = "".join(r["text"] for r in pipe.rows)
        for i in range(8, len(secret)):
            self.assertNotIn(secret[:i], everything, "a piece of the secret reached the window")
        self.assertEqual(self.shown(pipe), "the key is •••• done")

    def test_redaction_that_rewrites_shown_text_sends_the_draft_again(self):
        pipe = self.Pipe(redact=lambda s: s.replace("pass word", "••••"))
        d = self.draft(pipe)
        d("my pass ")
        self.now[0] = 1.0
        d("word is gone ")
        self.assertTrue(pipe.rows[-1].get("reset"))
        self.assertEqual(self.shown(pipe), "my •••• is gone ")

    def test_a_new_model_call_starts_a_new_draft(self):
        pipe = self.Pipe()
        steps = []
        d = worker.Draft(pipe, "t1", on_step=lambda: steps.append(1), clock=lambda: 9.0)
        d("I will read the file ")
        d(None)
        d("The answer ")
        d.flush(final=True)
        self.assertEqual((self.shown(pipe, 0), self.shown(pipe, 1)), ("I will read the file ", "The answer "))
        self.assertEqual(steps, [1])

    def test_an_engine_that_cannot_take_the_sink_just_does_not_stream(self):
        import types
        worker._sink(types.SimpleNamespace(ctx=object()), lambda t: None)    # object() takes no attribute: no error
        agent = types.SimpleNamespace(ctx=types.SimpleNamespace())
        worker._sink(agent, print)
        self.assertIs(agent.ctx.stream_sink, print)
        worker._sink(agent, None)
        self.assertIsNone(agent.ctx.stream_sink)

    def test_a_huge_answer_stops_streaming_at_its_cap(self):
        pipe = self.Pipe()
        d = worker.Draft(pipe, "t1", clock=lambda: 0.0)
        with mock.patch.object(worker, "STREAM_MAX", 100):
            for _ in range(50):
                d("abcdefghi ")
        d.flush(final=True)
        self.assertLessEqual(len(self.shown(pipe)), 110)


if __name__ == "__main__":
    unittest.main()
