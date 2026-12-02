"""Real gnoc chat turns through gnoc code, against a stand-in model. Skipped when gnoc chat's source is not next
to this repo (set GNOC_CHAT_APP to point at it)."""
import os
import subprocess
import tempfile
import time
import unittest

from helpers import FakeModel, Server, have_gnoc_chat


@unittest.skipUnless(have_gnoc_chat(), "gnoc chat source not found (set GNOC_CHAT_APP)")
class EngineTurns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = FakeModel()
        cls.srv = Server(engine=True, model=cls.model)
        cls.srv.login()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()
        cls.model.stop()

    def new_session(self):
        repo = tempfile.mkdtemp(dir=self.srv.home)
        subprocess.run(["git", "init", "-q", repo], check=True)
        status, s = self.srv.api("POST", "/api/sessions", {"repo": repo})
        self.assertEqual(status, 201, s)
        return s["id"], repo

    def send(self, sid, text):
        status, body = self.srv.api("POST", f"/api/sessions/{sid}/message", {"text": text})
        self.assertEqual(status, 202, body)
        return body["id"]

    def wait_for(self, sid, kind, after=0, timeout=60):
        evs = self.srv.events(sid, lambda e: any(x["t"] == kind for x in e), timeout=timeout, after=after)
        return evs, next(x for x in evs if x["t"] == kind)

    def test_the_worker_runs_the_engine_it_was_given(self):
        """The ready event names the gnoc chat release that was really imported, so a run against a different engine
        (GNOC_CHAT_APP) proves which one it exercised."""
        from helpers import GNOC_CHAT
        with open(os.path.join(GNOC_CHAT, "VERSION")) as fh:
            want = fh.read().strip()
        sid, _ = self.new_session()
        self.send(sid, "hello there")
        _, ready = self.wait_for(sid, "ready")
        self.assertEqual(ready["gnoc_version"], want)
        self.wait_for(sid, "turn_end", after=ready["seq"])

    def test_the_model_picker_lists_the_models_gnoc_chat_can_see(self):
        sid, _ = self.new_session()
        status, cat = self.srv.api("GET", f"/api/sessions/{sid}/models")
        self.assertEqual(status, 200, cat)
        self.assertIn("fake:latest", [r["name"] for r in cat["rows"]])
        self.assertTrue(any(r["current"] for r in cat["rows"]), cat)
        # the picker request must not disturb the worker: the next turn still runs
        self.send(sid, "hello")
        self.wait_for(sid, "turn_end")

    def test_the_answer_streams_while_it_is_written(self):
        """With a gnoc chat that has the stream sink, pieces of the answer arrive while the model is still writing,
        before any answer event; they never reach the session's log on disk. With an older one, none arrive and the
        answer comes whole at the end, as before 0.5.0."""
        from helpers import GNOC_CHAT
        with open(os.path.join(GNOC_CHAT, "scripts", "gnoc_core", "agent.py")) as fh:
            has_sink = "stream_sink" in fh.read()
        sid, _ = self.new_session()
        if not has_sink:
            self.send(sid, "hello there")
            evs, _ = self.wait_for(sid, "turn_end")
            self.assertNotIn("stream", [e["t"] for e in evs])
            self.assertIn("answer", [e["t"] for e in evs])
            return
        self.send(sid, "please answer slowly")
        evs, first = self.wait_for(sid, "stream")
        evs, second = self.wait_for(sid, "stream", after=first["seq"])
        self.assertEqual(second["id"], first["id"])
        self.assertNotIn("answer", [e["t"] for e in evs], "the pieces came after the answer, not while it was written")
        self.assertRegex(first["text"] + second["text"], r"word\d+ ")
        self.srv.api("POST", f"/api/sessions/{sid}/interrupt")
        self.wait_for(sid, "turn_end", after=second["seq"])
        with open(os.path.join(self.srv.data, "sessions", sid, "events.jsonl")) as fh:
            self.assertNotIn('"t": "stream"', fh.read())
        later = self.srv.events(sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=10)
        self.assertNotIn("stream", [e["t"] for e in later], "a window opened later replays the draft")

    def test_the_status_carries_the_usage_meter(self):
        sid, _ = self.new_session()
        self.send(sid, "hello there")
        evs, _ = self.wait_for(sid, "turn_end")
        status = [e for e in evs if e["t"] == "status"][-1]
        self.assertGreater(status["window"], 0)
        self.assertGreaterEqual(status["usage"]["calls"], 1)
        self.assertGreaterEqual(len(status["usage"]["models"]), 1)
        self.assertNotIn("cost", status["usage"], "gnoc chat reports no cost, so none may be made up")

    def test_the_review_marks_what_gnoc_wrote_and_undo_puts_it_back(self):
        sid, repo = self.new_session()
        self.send(sid, "please write a file hello.txt")
        _, ask = self.wait_for(sid, "approval")
        self.srv.api("POST", f"/api/sessions/{sid}/approve", {"id": ask["id"], "yes": True})
        _, end = self.wait_for(sid, "turn_end", after=ask["seq"])
        status, r = self.srv.api("GET", f"/api/sessions/{sid}/review")
        self.assertEqual(status, 200, r)
        self.assertIn("hello.txt", [g["path"] for g in r["gnoc"]], "gnoc chat's own record was not read")
        self.assertIn("hello.txt", [f["path"] for f in r["files"]])
        # the panel's "Undo gnoc's last write" is gnoc chat's own /undo, sent as a command
        self.send(sid, "/undo")
        self.wait_for(sid, "turn_end", after=end["seq"])
        self.assertFalse(os.path.exists(os.path.join(repo, "hello.txt")))

    def test_yes_runs_the_action(self):
        sid, repo = self.new_session()
        self.send(sid, "please write a file hello.txt")
        _, ask = self.wait_for(sid, "approval")
        self.assertEqual(ask["tool"], "write_file")
        self.assertFalse(os.path.exists(os.path.join(repo, "hello.txt")), "ran before the yes")
        self.assertEqual(self.srv.api("POST", f"/api/sessions/{sid}/approve", {"id": ask["id"], "yes": True})[0], 200)
        evs, _ = self.wait_for(sid, "turn_end", after=ask["seq"])
        self.assertTrue(os.path.exists(os.path.join(repo, "hello.txt")))
        done = next(e for e in evs if e["t"] == "approval_done")
        self.assertTrue(done["yes"])

    def test_no_stops_the_action(self):
        sid, repo = self.new_session()
        self.send(sid, "please write a file hello.txt")
        _, ask = self.wait_for(sid, "approval")
        self.srv.api("POST", f"/api/sessions/{sid}/approve", {"id": ask["id"], "yes": False})
        self.wait_for(sid, "turn_end", after=ask["seq"])
        self.assertFalse(os.path.exists(os.path.join(repo, "hello.txt")))

    def test_anything_but_true_is_no(self):
        sid, repo = self.new_session()
        self.send(sid, "please write a file hello.txt")
        _, ask = self.wait_for(sid, "approval")
        self.srv.api("POST", f"/api/sessions/{sid}/approve", {"id": ask["id"], "yes": "true"})
        self.wait_for(sid, "turn_end", after=ask["seq"])
        self.assertFalse(os.path.exists(os.path.join(repo, "hello.txt")))

    def test_auto_accept_edits_inside_the_folder_only(self):
        sid, repo = self.new_session()
        self.assertEqual(self.srv.api("POST", f"/api/sessions/{sid}/mode", {"mode": "edits"})[0], 200)
        self.send(sid, "please write a file hello.txt")
        evs, _ = self.wait_for(sid, "turn_end")
        kinds = [e["t"] for e in evs]
        self.assertIn("approval_auto", kinds)
        self.assertNotIn("approval", kinds)
        self.assertTrue(os.path.exists(os.path.join(repo, "hello.txt")))
        # a path outside the folder still asks, even in this mode
        start = evs[-1]["seq"]
        self.send(sid, "now write outside the folder")
        _, ask = self.wait_for(sid, "approval", after=start)
        self.srv.api("POST", f"/api/sessions/{sid}/approve", {"id": ask["id"], "yes": False})
        self.wait_for(sid, "turn_end", after=ask["seq"])
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(repo), "outside.txt")))

    def test_stop_ends_a_turn(self):
        sid, _ = self.new_session()
        self.send(sid, "please answer slowly")
        evs, start = self.wait_for(sid, "turn_start")
        time.sleep(2)
        t0 = time.time()
        self.assertEqual(self.srv.api("POST", f"/api/sessions/{sid}/interrupt")[0], 200)
        self.wait_for(sid, "turn_end", after=start["seq"], timeout=30)
        self.assertLess(time.time() - t0, 20)

    def test_one_turn_at_a_time(self):
        sid, _ = self.new_session()
        self.send(sid, "please answer slowly")
        self.wait_for(sid, "turn_start")
        status, body = self.srv.api("POST", f"/api/sessions/{sid}/message", {"text": "and another"})
        self.assertEqual(status, 409)
        self.srv.api("POST", f"/api/sessions/{sid}/interrupt")
        self.wait_for(sid, "turn_end")

    def test_history_survives_a_restart(self):
        sid, _ = self.new_session()
        self.send(sid, "hello there")
        self.wait_for(sid, "turn_end")
        self.srv.stop()
        self.srv.start()
        self.srv.login()
        status, state = self.srv.api("GET", "/api/state")
        self.assertIn(sid, [s["id"] for s in state["sessions"]])
        title = next(s for s in state["sessions"] if s["id"] == sid)["title"]
        self.assertEqual(title, "hello there")
        evs = self.srv.events(sid, lambda e: any(x["t"] == "answer" for x in e), timeout=10)
        self.assertIn("user", [e["t"] for e in evs])
        last = evs[-1]["seq"]
        self.send(sid, "and again")
        evs, ready = self.wait_for(sid, "ready", after=last)
        self.assertGreaterEqual(ready["turns"], 1, "the gnoc chat conversation did not carry over")
        self.wait_for(sid, "turn_end", after=ready["seq"])


if __name__ == "__main__":
    unittest.main()
