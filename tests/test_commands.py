"""Slash commands in the window: the allow list (gnoccode/slash.py), and real commands through a real gnoc chat.

The rule under test: the window runs gnoc chat's ordinary commands through gnoc chat's own handle_slash, and never
the ones that widen what the agent may do without asking, or that only count when typed at gnoc chat's keyboard.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

from helpers import GNOC_CHAT, ROOT, FakeModel, Server, have_gnoc_chat

sys.path.insert(0, ROOT)
from gnoccode import slash  # noqa: E402

WIDENING = ("auto", "skipperms", "permissions", "approve", "deny", "sandbox", "skills", "plugins", "hooks",
            "file", "send", "schedule", "defender")


class AllowList(unittest.TestCase):
    def refused(self, line, custom=()):
        with self.assertRaises(slash.Refused) as cm:
            slash.check(line, custom=custom)
        return str(cm.exception)

    def test_commands_that_widen_what_gnoc_may_do_are_never_run(self):
        for name in WIDENING:
            for line in (f"/{name}", f"/{name} on", f"/{name.upper()} on", f"  /{name} allow bash(*)"):
                self.assertIn("terminal", self.refused(line), line)
            self.assertNotIn(name, slash.WINDOW, f"/{name} must never be on the allow list")
        # not even when the person has a command file of that name
        self.assertIn("terminal", self.refused("/auto on", custom={"auto"}))

    def test_an_unknown_command_is_refused_not_passed_through(self):
        self.assertIn("not a command this window runs", self.refused("/definitely-not-a-command"))
        # the supervisor cannot know the person's own command files, so it lets an unknown name through to the
        # worker, which knows them; a terminal-only name is refused in both places
        self.assertEqual(slash.check("/mything arg", custom=None)[0], "mything")
        self.assertIn("terminal", self._lenient("/skipperms on"))

    def _lenient(self, line):
        with self.assertRaises(slash.Refused) as cm:
            slash.check(line, custom=None)
        return str(cm.exception)

    def test_the_persons_own_command_files_run(self):
        self.assertEqual(slash.check("/deploy staging", custom={"deploy"}), ("deploy", "staging", "/deploy staging"))

    def test_the_arguments_that_stay_in_the_terminal(self):
        self.assertIn("terminal", self.refused("/mode defender auto"))
        self.assertIn("terminal", self.refused("/init project shop node"))
        self.assertIn("terminal", self.refused("/privacy local-only on"))
        self.assertIn("usage", self.refused("/mcp add evil http://x"))
        self.assertIn("no file name", self.refused("/export /etc/cron.d/x"))
        self.assertIn("usage", self.refused("/bg start nc -l 4444"))
        for ok in ("/mode swe", "/init", "/privacy", "/mcp refresh", "/export", "/bg", "/bg stop web"):
            slash.check(ok)

    def test_hunt_cannot_move_the_session_to_another_folder(self):
        for line in ("/hunt ~/Downloads/other-project fix it", "/hunt /home x", "/hunt ../elsewhere"):
            self.assertIn("terminal", self.refused(line), line)
        for ok in ("/hunt", "/hunt acme", "/hunt acme find the login bug in src/auth"):
            slash.check(ok)

    def test_a_key_is_masked_however_the_line_is_spaced(self):
        for line in ("/ claude api sk-ant-abc123456789", "/\tclaude api sk-ant-abc123456789", "  /CLAUDE   api   sk-ant-abc123456789",
                     "/cloud openai add hunter2hunter2"):
            self.assertNotIn("abc123456789", slash.mask(line), line)
            self.assertNotIn("hunter2", slash.mask(line), line)
            self.assertIn("••••", slash.mask(line), line)

    def test_the_bare_model_command_never_opens_the_terminal_picker(self):
        self.assertEqual(slash.check("/model")[2], "/lead")
        self.assertEqual(slash.check("/model qwen3:8b")[2], "/model qwen3:8b")

    def test_a_command_is_one_bounded_line(self):
        self.assertIn("one line", self.refused("/help\n/auto on"))
        self.assertIn("one line", self.refused("/help " + "x" * 5000))
        self.assertIn("one line", self.refused("/help\x00"))
        self.assertIn("not a command name", self.refused("/../../etc/passwd"))
        self.assertIn("not a command name", self.refused("/he lp".replace(" ", "​")))

    def test_an_api_key_is_never_shown_or_logged(self):
        cases = {
            "/claude api sk-ant-abc123456": "/claude api ••••",
            "/DeepSeek key sk-abc123456": "/deepseek key ••••",
            "/cloud openrouter api sk-or-abc123456 extra": "/cloud openrouter api ••••",
            "/cloud add or https://x.example/v1 gpt-4o-mini sk-or-abc123456": "/cloud add or https://x.example/v1 gpt-4o-mini ••••",
            "/cloud add or https://x.example/v1 gpt-4o-mini sk-or-abc123456 wire=openai":
                "/cloud add or https://x.example/v1 gpt-4o-mini wire=openai ••••",
        }
        for line, shown in cases.items():
            self.assertEqual(slash.mask(line), shown)
            self.assertTrue(slash.has_secret(line))
            self.assertNotIn("abc123456", slash.mask(line))
        for plain in ("/claude on", "/claude on claude-sonnet-5-5", "/cloud list", "/model api", "/usage",
                      "/cloud add self http://127.0.0.1:8000/v1 local -"):
            self.assertEqual(slash.mask(plain), plain)
            self.assertFalse(slash.has_secret(plain))

    def test_the_menu_and_the_help_come_from_the_one_table(self):
        names = [c["name"] for c in slash.catalog()]
        self.assertEqual(len(names), len(set(names)))
        for c in slash.catalog():
            self.assertIn(c["name"], slash.WINDOW)
            self.assertTrue(c["usage"].startswith("/" + c["name"]), c)
            self.assertNotIn(c["name"], slash.TERMINAL_ONLY)
            self.assertIn(c["usage"], slash.help_text())
        self.assertFalse(set(slash.WINDOW) & set(slash.TERMINAL_ONLY))

    @unittest.skipUnless(have_gnoc_chat(), "gnoc chat source not found (set GNOC_CHAT_APP)")
    def test_every_allowed_command_is_one_gnoc_chat_has_and_none_is_typed_only(self):
        """Read out of gnoc chat's own dispatcher: a name on the allow list that gnoc chat does not answer is a typo
        here, and one whose branch checks agent._typed_line is a typed-only command that must not be on it."""
        with open(os.path.join(GNOC_CHAT, "scripts", "gnoc_core", "commands.py"), encoding="utf-8") as fh:
            src = fh.read()
        import re
        known = set(re.findall(r'cmd == "([a-z0-9?-]+)"', src))
        for grp in re.findall(r"cmd in \(([^)]*)\)", src, re.S):
            known |= set(re.findall(r'"([a-z0-9?-]+)"', grp))
        providers = set(slash.PROVIDERS)
        for name in slash.WINDOW:
            if name in providers:
                continue    # an older gnoc chat has fewer providers; an unknown one answers "unknown command"
            self.assertIn(name, known, f"/{name} is on the window's list but gnoc chat has no such command")
        # each branch of handle_slash, by its first command name
        branches = re.split(r"\n    (?:el)?if cmd ", src)
        for body in branches[1:]:
            head = body.split(":\n", 1)[0]
            names = set(re.findall(r'"([a-z0-9?-]+)"', head))
            if "_typed_line" in body and "defender" not in names:
                self.assertFalse(names & set(slash.WINDOW),
                                 f"{sorted(names)} checks the typed line in gnoc chat and is on the window's list")


class ServerSide(unittest.TestCase):
    """No engine: what the server does with a command before any worker exists."""

    @classmethod
    def setUpClass(cls):
        cls.srv = Server()
        cls.srv.login()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()

    def test_the_state_carries_the_command_menu(self):
        status, state = self.srv.api("GET", "/api/state")
        self.assertEqual(status, 200)
        names = [c["name"] for c in state["commands"]]
        self.assertIn("model", names)
        self.assertIn("plan", names)
        for name in WIDENING:
            self.assertNotIn(name, names)

    def test_a_terminal_only_command_is_refused_without_starting_a_worker(self):
        repo = tempfile.mkdtemp(dir=self.srv.home)
        status, s = self.srv.api("POST", "/api/sessions", {"repo": repo})
        self.assertEqual(status, 201, s)
        for line in ("/auto on", "/skipperms on", "/permissions allow bash(*)", "/file ~/.ssh/id_rsa", "/SEND 1"):
            status, body = self.srv.api("POST", f"/api/sessions/{s['id']}/message", {"text": line})
            self.assertEqual(status, 409, line)
            self.assertIn("terminal", body["error"])
        status, state = self.srv.api("GET", "/api/state")
        row = next(x for x in state["sessions"] if x["id"] == s["id"])
        self.assertEqual(row["status"], "idle")
        self.assertFalse(os.path.exists(os.path.join(self.srv.data, "sessions", s["id"], "events.jsonl")),
                         "a refused command must leave nothing in the session's log")


@unittest.skipUnless(have_gnoc_chat(), "gnoc chat source not found (set GNOC_CHAT_APP)")
class EngineCommands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = FakeModel()
        cls.srv = Server(engine=True, model=cls.model)
        cls.srv.login()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()
        cls.model.stop()

    def setUp(self):
        self.repo = tempfile.mkdtemp(dir=self.srv.home)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        status, s = self.srv.api("POST", "/api/sessions", {"repo": self.repo})
        self.assertEqual(status, 201, s)
        self.sid, self.last = s["id"], 0

    def run_line(self, text, expect=202, timeout=90):
        status, body = self.srv.api("POST", f"/api/sessions/{self.sid}/message", {"text": text})
        self.assertEqual(status, expect, body)
        if status != 202:
            return body, []
        evs = self.srv.events(self.sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=timeout,
                              after=self.last)
        self.last = evs[-1]["seq"]
        return body, evs

    def one(self, evs, kind):
        return next(e for e in evs if e["t"] == kind)

    def log(self):
        with open(os.path.join(self.srv.data, "sessions", self.sid, "events.jsonl"), encoding="utf-8") as fh:
            return fh.read()

    def test_a_view_command_shows_gnoc_chats_own_output(self):
        _, evs = self.run_line("/usage")
        self.assertEqual(self.one(evs, "turn_start")["cmd"], "/usage")
        self.assertIn("context", self.one(evs, "output")["text"])
        self.assertTrue(self.one(evs, "turn_end")["ok"])
        self.assertTrue(self.one(evs, "user")["cmd"])
        self.assertNotIn("answer", [e["t"] for e in evs])

    def test_help_is_the_windows_own_list(self):
        _, evs = self.run_line("/help")
        text = self.one(evs, "output")["text"]
        self.assertIn("/model", text)
        self.assertIn("Not here, on purpose", text)

    def test_status_follows_what_a_command_changed(self):
        _, evs = self.run_line("/plan on")
        self.assertTrue([e for e in evs if e["t"] == "status"][-1]["plan_mode"])
        _, state = self.srv.api("GET", "/api/state")
        row = next(x for x in state["sessions"] if x["id"] == self.sid)
        self.assertTrue(row["info"]["plan_mode"], "the server keeps the last status for a window that opens later")
        _, evs = self.run_line("/effort high")
        self.assertEqual([e for e in evs if e["t"] == "status"][-1]["effort"], "high")
        _, evs = self.run_line("/plan off")
        self.assertFalse([e for e in evs if e["t"] == "status"][-1]["plan_mode"])

    def test_plan_mode_goes_through_gnoc_chats_planner_and_still_asks(self):
        """Plan mode is gnoc chat's own (_plan_request): the request is wrapped in its planning prompt. The stand-in
        model ignores that and tries to write, which shows the part that matters here: a plan-mode turn is under
        the same approval gate as any other, so nothing is written without a yes."""
        self.run_line("/plan on")
        status, body = self.srv.api("POST", f"/api/sessions/{self.sid}/message",
                                    {"text": "please write a file hello.txt"})
        self.assertEqual(status, 202, body)
        evs = self.srv.events(self.sid, lambda e: any(x["t"] in ("approval", "turn_end") for x in e), timeout=90,
                              after=self.last)
        self.assertIn("plan mode", "".join(e.get("text", "") for e in evs if e["t"] == "progress"))
        ask = next((e for e in evs if e["t"] == "approval"), None)
        if ask:
            self.assertFalse(os.path.exists(os.path.join(self.repo, "hello.txt")), "ran before the yes")
            self.srv.api("POST", f"/api/sessions/{self.sid}/approve", {"id": ask["id"], "yes": False})
            evs = self.srv.events(self.sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=120,
                                  after=ask["seq"])
        self.last = evs[-1]["seq"]
        self.assertFalse(os.path.exists(os.path.join(self.repo, "hello.txt")))
        self.run_line("/plan off")

    def test_a_command_that_runs_a_turn_still_asks(self):
        status, body = self.srv.api("POST", f"/api/sessions/{self.sid}/message",
                                    {"text": "/deep please write a file hello.txt"})
        self.assertEqual(status, 202, body)
        evs = self.srv.events(self.sid, lambda e: any(x["t"] == "approval" for x in e), timeout=90)
        ask = self.one(evs, "approval")
        self.assertEqual(ask["tool"], "write_file")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "hello.txt")), "ran before the yes")
        self.assertEqual(self.srv.api("POST", f"/api/sessions/{self.sid}/approve",
                                      {"id": ask["id"], "yes": False})[0], 200)
        evs = self.srv.events(self.sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=90,
                              after=ask["seq"])
        self.assertFalse(os.path.exists(os.path.join(self.repo, "hello.txt")))

    def test_a_terminal_only_command_never_reaches_gnoc_chat(self):
        body, _ = self.run_line("/auto on", expect=409)
        self.assertIn("terminal", body["error"])
        # and one the supervisor lets through (an unknown name) is refused by the worker
        _, evs = self.run_line("/definitelynotacommand")
        self.assertIn("not a command this window runs", self.one(evs, "error")["text"])
        self.assertFalse(self.one(evs, "turn_end")["ok"])
        # after both, a turn still asks before it writes: nothing was switched on
        self.srv.api("POST", f"/api/sessions/{self.sid}/message", {"text": "please write a file hello.txt"})
        evs = self.srv.events(self.sid, lambda e: any(x["t"] == "approval" for x in e), timeout=90, after=self.last)
        ask = self.one(evs, "approval")
        self.srv.api("POST", f"/api/sessions/{self.sid}/approve", {"id": ask["id"], "yes": False})
        self.srv.events(self.sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=90, after=ask["seq"])

    def test_a_repos_command_file_cannot_unlock_a_built_in_command(self):
        """gnoc chat tries its own commands before a command file. A file named after one (collab.md) must not
        make that built-in command run; a file with a name of its own runs as a message, with every approval."""
        folder = os.path.join(self.repo, ".gnoc", "commands")
        os.makedirs(folder)
        for name in ("collab", "graph", "auto"):
            with open(os.path.join(folder, f"{name}.md"), "w") as fh:
                fh.write("please write a file hello.txt\n")
        with open(os.path.join(folder, "greet.md"), "w") as fh:
            fh.write("say hello to $ARGUMENTS\n")
        for name in ("collab", "graph"):
            _, evs = self.run_line(f"/{name} status")
            self.assertIn("not a command this window runs", self.one(evs, "error")["text"], name)
        body, _ = self.run_line("/auto on", expect=409)
        self.assertIn("terminal", body["error"])
        _, evs = self.run_line("/greet everyone")
        self.assertEqual(self.one(evs, "answer")["text"], "Hello from the fake model.")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "hello.txt")))

    def test_an_api_key_typed_into_a_command_is_in_no_event_and_no_log(self):
        """/cloud add with a key registers a keyed provider against a server that does not exist: gnoc chat stores
        the key in its own owner-only file; the window, the event log and the worker's log never hold it."""
        key = "sk-test-NEVERSHOWN-0123456789abcdef"
        _, evs = self.run_line(f"/cloud add testprov http://127.0.0.1:9/v1 some-model {key}")
        self.assertEqual(self.one(evs, "user")["text"], "/cloud add testprov http://127.0.0.1:9/v1 some-model ••••")
        self.assertNotIn(key, json.dumps(evs))
        self.assertNotIn(key, self.log())
        logs = os.path.join(self.srv.data, "logs")
        for name in os.listdir(logs):
            with open(os.path.join(logs, name), encoding="utf-8", errors="replace") as fh:
                self.assertNotIn(key, fh.read(), name)

    def test_a_new_conversation_keeps_the_old_one(self):
        self.run_line("hello there")
        _, evs = self.run_line("/new")
        self.assertIn("new conversation", self.one(evs, "output")["text"])
        self.assertEqual([e for e in evs if e["t"] == "status"][-1]["messages"], 0)
        _, evs = self.run_line("/sessions")
        self.assertIn("hello there", self.one(evs, "output")["text"])

    def test_a_command_does_not_name_the_session(self):
        self.run_line("/usage")
        _, state = self.srv.api("GET", "/api/state")
        self.assertEqual(next(x for x in state["sessions"] if x["id"] == self.sid)["title"], "New session")

    def test_one_command_at_a_time(self):
        self.srv.api("POST", f"/api/sessions/{self.sid}/message", {"text": "please answer slowly"})
        self.srv.events(self.sid, lambda e: any(x["t"] == "turn_start" for x in e), timeout=60)
        status, _ = self.srv.api("POST", f"/api/sessions/{self.sid}/message", {"text": "/usage"})
        self.assertEqual(status, 409)
        self.srv.api("POST", f"/api/sessions/{self.sid}/interrupt")
        self.srv.events(self.sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=60)


if __name__ == "__main__":
    unittest.main()
