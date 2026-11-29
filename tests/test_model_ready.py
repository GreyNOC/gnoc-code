"""gnoc code runs gnoc chat's own start-up model check before each turn (worker.model_ready). On a real Windows PC
gnoc's engine had stopped, the gateway seam does not wake it, and a turn failed with `Connection refused`."""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gnoccode import worker  # noqa: E402

from helpers import FakeModel, Server, have_gnoc_chat  # noqa: E402


class G:
    @staticmethod
    def role_spec(role):
        return {"lead": "big@local", "worker": "small@local"}[role]


def fake_setup(result=None, error=None):
    calls = []

    def usable(lead, wrk):
        calls.append((lead, wrk))
        if error:
            raise error
        return result

    return types.SimpleNamespace(usable=usable), calls


class ModelReady(unittest.TestCase):
    def check(self, setup, env=None):
        with mock.patch.dict(sys.modules, {"gnoc_setup": setup}), mock.patch.dict(os.environ, env or {}):
            os.environ.pop("GNOC_NO_SETUP", None) if not env else None
            return worker.model_ready(G)

    def test_asks_gnoc_chat_with_both_roles(self):
        setup, calls = fake_setup((True, "lead big on this computer"))
        self.assertEqual(self.check(setup), (True, "lead big on this computer"))
        self.assertEqual(calls, [("big@local", "small@local")])

    def test_passes_on_the_reason(self):
        setup, _ = fake_setup((False, "no model server is running on this computer"))
        self.assertEqual(self.check(setup), (False, "no model server is running on this computer"))

    def test_a_broken_check_never_blocks_a_turn(self):
        setup, _ = fake_setup(error=RuntimeError("boom"))
        self.assertEqual(self.check(setup), (True, ""))

    def test_a_gnoc_chat_without_the_check_is_ready(self):
        with mock.patch.dict(sys.modules, {"gnoc_setup": None}):
            os.environ.pop("GNOC_NO_SETUP", None)
            self.assertEqual(worker.model_ready(G), (True, ""))

    def test_gnoc_no_setup_skips_it_as_in_gnoc_chat(self):
        setup, calls = fake_setup((False, "down"))
        self.assertEqual(self.check(setup, {"GNOC_NO_SETUP": "1"}), (True, ""))
        self.assertEqual(calls, [])


@unittest.skipUnless(have_gnoc_chat(), "gnoc chat source not found (set GNOC_CHAT_APP)")
class NoModelServer(unittest.TestCase):
    """The real engine and the real check, with the model server gone: the turn says so in words, and the session
    is still there for the next turn."""

    def test_the_turn_says_why(self):
        model = FakeModel()
        srv = Server(engine=True, model=model)
        try:
            srv.login()
            model.stop()
            repo = os.path.join(srv.home, "proj")
            os.makedirs(repo)
            status, s = srv.api("POST", "/api/sessions", {"repo": repo})
            self.assertEqual(status, 201, s)
            self.assertEqual(srv.api("POST", f"/api/sessions/{s['id']}/message", {"text": "hello"})[0], 202)
            evs = srv.events(s["id"], lambda e: any(x["t"] == "turn_end" for x in e), timeout=90)
            err = next(e for e in evs if e["t"] == "error")
            self.assertIn("gnoc has no working model yet", err["text"])
            self.assertIn("gnoc setup", err["text"])
            self.assertNotIn("Connection refused", err["text"])
            self.assertFalse(next(e for e in evs if e["t"] == "turn_end")["ok"])
            self.assertEqual(srv.api("GET", "/api/state")[0], 200)
        finally:
            srv.cleanup()


if __name__ == "__main__":
    unittest.main()
