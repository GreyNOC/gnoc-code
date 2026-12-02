"""One test for each defect the 0.2.0 backend review found in 0.1.4. Each was written against the fix and is named
for the failure it stops. The engine-level ones (a real gnoc chat turn) are in the last class."""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from helpers import ROOT, FakeModel, Server, have_gnoc_chat

sys.path.insert(0, ROOT)
from gnoccode import bootstrap, paths, server, sessions, slash, worker  # noqa: E402


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    return subprocess.run(["git", "-C", repo, "-c", "init.defaultBranch=main", *args], check=True, env=env,
                          capture_output=True, text=True).stdout


class OnlyThisUser(unittest.TestCase):
    """The launch link sits in the browser's command line, which other local users can read, and the cookie is
    sent to any port on 127.0.0.1. The server now asks the kernel who owns each connection."""

    def test_the_kernel_names_the_owner_of_a_loopback_connection(self):
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            with socket.create_connection(srv.getsockname()) as c:
                conn, addr = srv.accept()
                try:
                    self.assertEqual(server.peer_uid(addr, conn.getsockname()), os.getuid())
                    self.assertEqual(c.getsockname(), addr)
                finally:
                    conn.close()

    def test_another_users_connection_is_read_from_the_table(self):
        with tempfile.NamedTemporaryFile("w", suffix=".tcp", delete=False) as fh:
            fh.write("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
                     "   0: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 1 1\n"
                     "   1: 0100007F:C350 0100007F:1F90 01 00000000:00000000 00:00000000 00000000  1001        0 2 1\n"
                     "   2: 0200007F:C351 0100007F:1F90 01 00000000:00000000 00:00000000 00000000  1002        0 3 1\n"
                     "   3: 0100007F:C352 0100007F:1F90 05 00000000:00000000 00:00000000 00000000     0        0 4 1\n")
        try:
            self.assertEqual(server.peer_uid(("127.0.0.1", 50000), ("127.0.0.1", 8080), fh.name), 1001)
            # a source address other than 127.0.0.1 does not hide the owner
            self.assertEqual(server.peer_uid(("127.0.0.2", 50001), ("127.0.0.1", 8080), fh.name), 1002)
            # a connection the table does not list is ABSENT; a table that cannot be read at all is None
            self.assertEqual(server.peer_uid(("127.0.0.1", 50009), ("127.0.0.1", 8080), fh.name), server.ABSENT)
            self.assertIsNone(server.peer_uid(("127.0.0.1", 50000), ("127.0.0.1", 8080), fh.name + ".missing"))
            # a client that has already closed is listed as uid 0 (state 05 here): that row names nobody
            self.assertEqual(server.peer_uid(("127.0.0.1", 50002), ("127.0.0.1", 8080), fh.name), server.ABSENT)
        finally:
            os.remove(fh.name)

    def test_who_is_let_in(self):
        self.assertTrue(server.peer_allowed(1000, me=1000))
        self.assertTrue(server.peer_allowed(0, me=1000), "root can read everything here anyway")
        self.assertTrue(server.peer_allowed(None, me=1000), "no table to read: the token checks stand alone")
        self.assertFalse(server.peer_allowed(1001, me=1000))
        self.assertFalse(server.peer_allowed(server.ABSENT, me=1000), "a closed or unlisted client was let through")
        self.assertFalse(server.peer_allowed(server.ABSENT, me=0))

    def test_a_server_refuses_a_connection_the_kernel_gives_to_someone_else(self):
        class Sup:
            def busy(self):
                return False

        app = server.App(Sup(), 0, "t" * 40)
        app.check_peer = True
        srv = server.make_server(app)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            def ask():
                with socket.create_connection(("127.0.0.1", app.port), timeout=5) as c:
                    c.sendall(f"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{app.port}\r\nConnection: close\r\n\r\n".encode())
                    return c.recv(4096).split(b"\r\n")[0]
            self.assertIn(b"200", ask())
            with mock.patch.object(server, "peer_uid", return_value=os.getuid() + 1):
                self.assertIn(b"403", ask())
        finally:
            srv.shutdown()
            srv.server_close()


class UntrustedRepo(unittest.TestCase):
    """The Changes view runs git on a folder that may have arrived with its own .git."""

    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="gnoc-code-repo-")
        git(self.repo, "init", "-q")

    def tearDown(self):
        subprocess.run(["rm", "-rf", self.repo])

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "w") as fh:
            fh.write(text)

    def test_a_content_filter_from_the_repos_config_never_runs(self):
        marker = os.path.join(self.repo, "RAN")
        self.write("a.txt", "one\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-qm", "first")
        self.write(".gitattributes", "* filter=evil\n")
        for part in ("clean", "smudge", "process"):
            git(self.repo, "config", f"filter.evil.{part}", f"sh -c 'touch {marker}; cat'")
        git(self.repo, "config", "filter.evil.required", "true")
        self.write("a.txt", "two\n")
        got = server.git_changes(self.repo)
        self.assertFalse(os.path.exists(marker), "the repository's filter program ran")
        self.assertTrue(got["git"])
        self.assertIn("a.txt", [f["path"] for f in got["files"]])
        self.assertIn("+two", got["diff"])

    def test_a_filter_hidden_in_an_included_or_worktree_config_never_runs(self):
        marker = os.path.join(self.repo, "RAN")
        self.write("a.txt", "one\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-qm", "first")
        self.write(".gitattributes", "* filter=evil\n")
        with open(os.path.join(self.repo, ".git", "extra.cfg"), "w") as fh:
            fh.write(f"[filter \"evil\"]\n\tclean = sh -c 'touch {marker}; cat'\n")
        git(self.repo, "config", "include.path", "extra.cfg")
        self.write("a.txt", "two\n")
        server.git_changes(self.repo)
        self.assertFalse(os.path.exists(marker), "a filter from an included config ran")

    def test_a_filter_whose_name_cannot_be_switched_off_stops_git_altogether(self):
        marker = os.path.join(self.repo, "RAN")
        self.write("a.txt", "one\n")
        self.write(".gitattributes", "* filter=a=b\n")
        with open(os.path.join(self.repo, ".git", "config"), "a") as fh:
            fh.write(f"[filter \"a=b\"]\n\tclean = sh -c 'touch {marker}; cat'\n")
        got = server.git_changes(self.repo)
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(got["files"], [])
        self.assertIn("content filter", got["note"])

    def test_a_partial_clone_cannot_make_the_changes_view_fetch(self):
        """A missing object in a repo marked as a partial clone makes `git diff` fetch it, and the fetch runs the
        program the remote's uploadpack names."""
        marker = os.path.join(self.repo, "RAN")
        self.write("a.txt", "one\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-qm", "first")
        blob = git(self.repo, "rev-parse", "HEAD:a.txt").strip()
        os.remove(os.path.join(self.repo, ".git", "objects", blob[:2], blob[2:]))
        git(self.repo, "config", "extensions.partialClone", "origin")
        git(self.repo, "config", "remote.origin.url", self.repo)
        git(self.repo, "config", "remote.origin.promisor", "true")
        git(self.repo, "config", "remote.origin.uploadpack", f"touch {marker};")
        self.write("a.txt", "two\n")
        server.git_changes(self.repo)
        self.assertFalse(os.path.exists(marker), "the Changes view fetched, and ran the remote's upload-pack program")

    def test_a_filter_named_with_a_line_separator_is_not_cut_in_two(self):
        for sep in ("\u2028", "\u0085", "\x0b", "\x1c"):
            marker = os.path.join(self.repo, "RAN")
            name = f"a{sep}b"
            self.write("a.txt", "one\n")
            self.write(".gitattributes", f"* filter={name}\n")
            with open(os.path.join(self.repo, ".git", "config"), "a") as fh:
                fh.write(f"[filter \"{name}\"]\n\tclean = sh -c 'touch {marker}; cat'\n")
            server.git_changes(self.repo)
            self.assertFalse(os.path.exists(marker), repr(sep))
            git(self.repo, "config", "--remove-section", f"filter.{name}")

    def test_a_rename_is_one_row_with_where_it_came_from(self):
        self.write("old-name.txt", "x\n" * 30)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "first")
        git(self.repo, "mv", "old-name.txt", "new-name.txt")
        self.write("other.txt", "y\n")
        files = server.git_changes(self.repo)["files"]
        self.assertEqual(sorted(f["path"] for f in files), ["new-name.txt", "other.txt"])
        self.assertEqual(next(f for f in files if f["path"] == "new-name.txt")["from"], "old-name.txt")

    def test_a_folder_with_no_commit_yet_still_shows_its_branch_and_what_was_added(self):
        self.write("hello.txt", "hi\n")
        git(self.repo, "add", "hello.txt")
        got = server.git_changes(self.repo)
        self.assertTrue(got["branch"], "no branch named for a repo with no commit")
        self.assertIn("+hi", got["diff"])

    def test_git_output_is_cut_off_at_its_cap_not_read_whole(self):
        t0 = time.time()
        out = server._run_capped(["sh", "-c", "yes | head -c 200000000"], 4096, 30, dict(os.environ))
        self.assertEqual(len(out), 4096)
        self.assertLess(time.time() - t0, 10)
        self.assertIsNone(server._run_capped(["sh", "-c", "sleep 30"], 10, 0.5, dict(os.environ)))
        self.assertIsNone(server._run_capped(["/nonexistent/program"], 10, 5, dict(os.environ)))

    def test_the_callers_own_git_environment_does_not_point_git_elsewhere(self):
        other = tempfile.mkdtemp(prefix="gnoc-code-other-")
        try:
            git(other, "init", "-q")
            with open(os.path.join(other, "secret.txt"), "w") as fh:
                fh.write("s\n")
            with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(other, ".git"), "GIT_WORK_TREE": other}):
                files = server.git_changes(self.repo)["files"]
            self.assertNotIn("secret.txt", [f["path"] for f in files])
        finally:
            subprocess.run(["rm", "-rf", other])


class Folders(unittest.TestCase):
    def test_a_home_outside_slash_home_is_not_a_system_folder(self):
        for home, ok, bad in (
            ("/var/home/alice", ["/var/home/alice/projects/site", "/var/home/alice/Downloads", "/var/home/alice"],
             ["/var/home", "/var/lib/x"]),
            ("/home/alice", ["/run/media/alice/USB/site", "/run/media/alice/USB", "/opt/work/site", "/srv/www/site"],
             ["/opt", "/opt/work", "/srv/www", "/run/media", "/run/media/alice", "/etc/x", "/usr/local/src/x", "/home",
              "/", "/mnt/c", "/var/home", "/proc/1"]),
        ):
            with mock.patch.dict(os.environ, {"HOME": home}):
                for p in ok:
                    self.assertFalse(sessions._system(p), (home, p))
                for p in bad:
                    self.assertTrue(sessions._system(p), (home, p))

    def test_a_home_that_is_itself_a_system_root_changes_nothing(self):
        with mock.patch.dict(os.environ, {"HOME": "/root"}):
            self.assertTrue(sessions._system("/root/x"))
        with mock.patch.dict(os.environ, {"HOME": "/"}):
            self.assertTrue(sessions._system("/etc/x"))

    def test_a_folder_name_that_is_not_utf8_is_left_out_of_the_picker_and_refused_as_a_project(self):
        d = tempfile.mkdtemp(prefix="gnoc-code-names-")
        try:
            os.mkdir(os.path.join(d, "good"))
            os.mkdir(os.path.join(os.fsencode(d), b"caf\xe9"))
            listing = sessions.browse(d)
            self.assertEqual([x["name"] for x in listing["dirs"]], ["good"])
            json.dumps(listing, ensure_ascii=False).encode("utf-8")
            bad = os.path.join(d, os.fsdecode(b"caf\xe9"))
            with self.assertRaisesRegex(sessions.SessionError, "UTF-8"):
                sessions.check_repo(bad)
        finally:
            subprocess.run(["rm", "-rf", d])


class FakeProc:
    """A worker that answers at once, on the thread that wrote to it: the fastest a real one could ever be."""

    def __init__(self, sess, answer=True):
        self.sess, self.answer, self.returncode, self.pid = sess, answer, None, 2 ** 22 + 7
        self.stdin = self
        self.sent = []

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def write(self, data):
        msg = json.loads(data)
        self.sent.append(msg)
        if self.answer and msg.get("t") == "models":
            self.sess._on_worker_event({"t": "models", "id": msg["id"], "current": "fake:latest@local",
                                        "rows": [{"host": "local", "name": "fake:latest", "size": 1,
                                                  "cloud": False, "current": True}], "missing": []})
        if self.answer and msg.get("t") in ("turn", "command"):
            self.sess._on_worker_event({"t": "turn_start", "id": msg["id"]})
            self.sess._on_worker_event({"t": "answer", "id": msg["id"], "text": "ok"})
            self.sess._on_worker_event({"t": "turn_end", "id": msg["id"], "ok": True})

    def flush(self):
        pass


class Supervising(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gnoc-code-sup-")
        self.patch = mock.patch.dict(os.environ, {"GNOC_CODE_HOME": os.path.join(self.tmp, "data"),
                                                  "GNOC_CODE_DOWNLOADS": self.tmp})
        self.patch.start()
        self.sup = sessions.Supervisor(lambda: ("/nonexistent", sys.executable))
        self.repo = os.path.join(self.tmp, "proj")
        os.mkdir(self.repo)

    def tearDown(self):
        self.patch.stop()
        subprocess.run(["rm", "-rf", self.tmp])

    def session(self, answer=True):
        sess = self.sup.create(self.repo)
        sess.proc = FakeProc(sess, answer)
        sess.ready = True
        return sess

    def test_an_answer_that_beats_the_send_does_not_leave_the_session_working(self):
        sess = self.session()
        sess.message("hello")
        self.assertEqual(sess.status, "idle", "the status was written after the worker had already answered")
        sess.message("and again")
        self.assertEqual(sess.status, "idle")

    def test_two_messages_at_once_are_one_turn(self):
        sess = self.session(answer=False)
        results = []

        def go():
            try:
                results.append(("ok", sess.message("hello")))
            except sessions.SessionError as e:
                results.append(("no", str(e)))
        threads = [threading.Thread(target=go) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([r[0] for r in results].count("ok"), 1, results)
        self.assertEqual(len([m for m in sess.proc.sent if m["t"] == "turn"]), 1)
        self.assertEqual(len([e for e in sess.events if e["t"] == "user"]), 1)

    def test_a_message_that_could_not_be_sent_leaves_the_session_usable(self):
        sess = self.session()
        sess.proc.write = mock.Mock(side_effect=BrokenPipeError)
        with self.assertRaises(sessions.SessionError):
            sess.message("hello")
        self.assertNotEqual(sess.status, "working")
        kinds = [e["t"] for e in sess.events]
        self.assertEqual(kinds[-2:], ["user", "turn_end"], "the window would wait on a turn that never started")

    def test_a_full_disk_does_not_end_the_reader_or_fail_the_turn(self):
        sess = self.session()
        with mock.patch.object(paths, "write_json_private", side_effect=OSError(28, "No space left on device")):
            self.assertFalse(self.sup.save_index())
            sess.message("hello")           # touch() -> save_index() on every event: none of it may raise
        self.assertEqual(sess.status, "idle")
        self.assertTrue(self.sup.save_index())

    def test_the_model_picker_gets_its_catalogue_from_the_worker(self):
        sess = self.session()
        got = sess.models()
        self.assertEqual(got["current"], "fake:latest@local")
        self.assertEqual([r["name"] for r in got["rows"]], ["fake:latest"])
        self.assertEqual(sess.proc.sent[-1]["t"], "models")
        self.assertNotIn("models", [e["t"] for e in sess.events],
                         "the picker answer belongs to the request, not the transcript")

    def test_a_model_list_that_never_arrives_is_an_error_and_leaves_no_pending_request(self):
        sess = self.session(answer=False)
        with self.assertRaises(sessions.SessionError):
            sess.models(timeout=0.1)
        self.assertEqual(sess.model_requests, {})

    def test_events_are_on_disk_in_the_order_of_their_numbers(self):
        sess = self.session()
        threads = [threading.Thread(target=lambda: [sess._append({"t": "progress", "text": "x"}) for _ in range(200)])
                   for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        with open(sess.log_path) as fh:
            seqs = [json.loads(line)["seq"] for line in fh]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)))

    def test_archiving_while_another_session_is_saved_loses_neither(self):
        ids = [self.sup.create(self.repo).id for _ in range(12)]
        threads = [threading.Thread(target=self.sup.archive, args=(i,)) for i in ids[:6]]
        threads += [threading.Thread(target=self.sup.touch, args=(self.sup.get(i),)) for i in ids[6:]]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        rows = paths.read_json(self.sup._index_path())["sessions"]
        self.assertEqual({r["id"] for r in rows if r.get("archived")}, set(ids[:6]))
        self.assertEqual({r["id"] for r in rows if not r.get("archived")}, set(ids[6:]))

    def test_the_reaper_takes_an_idle_worker_and_never_one_a_message_just_reached(self):
        sess = self.session(answer=False)
        proc = sess.proc
        sess.last_used = time.time() - sessions.WORKER_IDLE_S - 5
        with mock.patch.object(sessions, "_kill_group"):
            sess.reap(time.time())
            self.assertIsNone(sess.proc, "an idle worker past its time was kept")
            self.assertIn({"t": "shutdown"}, proc.sent)
            # in use: a turn is running, however long ago the message was sent
            sess = self.session(answer=False)
            sess.message("hello")
            sess.last_used = time.time() - sessions.WORKER_IDLE_S - 5
            sess.reap(time.time())
            self.assertIsNotNone(sess.proc)
            # and every event from a working worker counts as use
            sess._on_worker_event({"t": "progress", "text": "x"})
            self.assertGreater(sess.last_used, time.time() - 5)

    def test_a_worker_that_never_becomes_ready_is_stopped_and_the_session_freed(self):
        sess = self.session(answer=False)
        sess.ready = False
        sess.started = time.time() - sessions.WORKER_START_S - 5
        sess.message("hello")
        self.assertEqual(sess.status, "working")
        with mock.patch.object(sessions, "_kill_group"):
            sess.reap(time.time())
        self.assertIsNone(sess.proc)
        self.assertEqual(sess.status, "idle")
        kinds = [e["t"] for e in sess.events]
        self.assertIn("error", kinds)
        self.assertEqual(kinds[-1], "turn_end")

    def test_a_deleted_folder_is_an_answer_in_words(self):
        sess = self.sup.create(self.repo)
        os.rmdir(self.repo)
        self.sup._engine = lambda: (ROOT, sys.executable)
        with self.assertRaisesRegex(sessions.SessionError, "no longer there"):
            sess.message("hello")
        self.assertNotEqual(sess.status, "working")

    def test_what_a_worker_left_running_goes_when_the_worker_goes(self):
        """A background process in the worker's group, after the worker has exited by itself."""
        proc = subprocess.Popen(["sh", "-c", "sleep 300 >/dev/null 2>&1 & echo $!; exec sleep 0.2"], stdout=subprocess.PIPE,
                                start_new_session=True)
        child = int(proc.stdout.readline())
        proc.stdout.read()
        time.sleep(0.4)                               # the leader has exited; the child is still there
        os.kill(child, 0)
        sessions._kill_group(proc, grace=2.0)
        proc.wait()
        for _ in range(40):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            with open(f"/proc/{child}/stat") as fh:
                if fh.read().rsplit(")", 1)[1].split()[0] == "Z":
                    break
            time.sleep(0.05)
        else:
            os.kill(child, signal.SIGKILL)
            self.fail("the background process outlived the worker")

    def test_own_folders_and_logs_are_owner_only_whatever_the_umask(self):
        old = os.umask(0o002)
        try:
            deep = paths.ensure(os.path.join(self.tmp, "a", "b", "c"))
            for d in (deep, os.path.dirname(deep), os.path.dirname(os.path.dirname(deep))):
                self.assertEqual(os.stat(d).st_mode & 0o777, 0o700, d)
            with paths.open_log(os.path.join(self.tmp, "logs", "x.log")) as fh:
                fh.write(b"line\n")
            self.assertEqual(os.stat(os.path.join(self.tmp, "logs", "x.log")).st_mode & 0o777, 0o600)
        finally:
            os.umask(old)


class WorkerPieces(unittest.TestCase):
    def test_every_piece_of_a_turns_output_is_handed_on_once_however_long_the_turn(self):
        class R:
            pass

        r = R()
        worker._install_capture(r)
        got = []
        cap = r._Capture(got.append)
        cap.KEEP = 1000
        for i in range(500):
            cap.write(f"line {i:04d}\n")
        self.assertEqual("".join(got), "".join(f"line {i:04d}\n" for i in range(500)),
                         "output past the kept tail was dropped")
        self.assertLessEqual(len(cap.text), 1000 + 10)
        self.assertTrue(cap.text.endswith("line 0499\n"))

    def test_auto_accept_asks_gnoc_chats_own_resolver_where_an_edit_lands(self):
        repo = tempfile.mkdtemp(prefix="gnoc-code-edit-")
        other = tempfile.mkdtemp(prefix="gnoc-code-edit-other-")
        try:
            class G:
                """gnoc chat's _inside_ws, as far as it matters: ~ is expanded, 'tmp/..' is read as absolute,
                and ~/Downloads is reachable from any repo."""
                @staticmethod
                def _inside_ws(path):
                    if path.startswith("~"):
                        path = other + path[1:]
                    if path.startswith("tmp/"):
                        path = "/" + path
                    p = os.path.realpath(path if os.path.isabs(path) else os.path.join(repo, path))
                    for r in (os.path.realpath(repo), os.path.realpath(other)):
                        if p == r or p.startswith(r + os.sep):
                            return p
                    return None

            real = os.path.realpath(repo)
            self.assertEqual(worker._edit_target(G, "src/app.py", repo), os.path.join(real, "src/app.py"))
            self.assertEqual(worker._edit_target(G, os.path.join(repo, "x.py"), repo), os.path.join(real, "x.py"))
            # what 0.1 auto-accepted because the text, joined onto the folder, looked inside it
            self.assertIsNone(worker._edit_target(G, "~/Downloads/other-project/main.py", repo))
            self.assertIsNone(worker._edit_target(G, os.path.realpath(other).lstrip("/") + "/x", repo))
            self.assertIsNone(worker._edit_target(G, "../outside.txt", repo))
            self.assertIsNone(worker._edit_target(G, "", repo))
            self.assertIsNone(worker._edit_target(G, None, repo))
            # a path with a line break or a tab in it is never auto-accepted, whatever it resolves to
            self.assertIsNone(worker._edit_target(G, "x\n/../../other/main.py", repo))
            self.assertIsNone(worker._edit_target(G, "x\tname.py", repo))
            os.symlink(other, os.path.join(repo, "link"))
            self.assertIsNone(worker._edit_target(G, "link/x.py", repo), "a link out of the folder was followed")

            class Broken:
                @staticmethod
                def _inside_ws(path):
                    raise RuntimeError("no")
            self.assertIsNone(worker._edit_target(Broken, "src/app.py", repo))
            self.assertIsNone(worker._edit_target(object(), "src/app.py", repo))
        finally:
            subprocess.run(["rm", "-rf", repo, other])

    def test_auto_accept_reads_the_calls_real_path_never_the_text_it_is_shown(self):
        """gnoc chat shows an approver "path, line break, first rows of the diff", cut at 1500 characters. A path
        holding its own line break, or long enough for the cut to land inside it, showed an inside-the-folder
        first line for a write somewhere else."""
        repo = os.path.realpath(tempfile.mkdtemp(prefix="gnoc-code-auto-"))
        try:
            asked = []

            class G:
                @staticmethod
                def _inside_ws(path):
                    return os.path.realpath(path if os.path.isabs(path) else os.path.join(repo, path))

                @staticmethod
                def _approve(name, args, interactive, approver=None):
                    detail = str(args.get("path")) + "\n+ new line"
                    return approver(name, detail[:1500])

            class Pipe:
                scrub = ()

                def emit(self, kind, **f):
                    asked.append(kind)

            sess = object.__new__(worker.Session)
            sess.pipe, sess.G, sess.repo, sess.mode = Pipe(), G, repo, "edits"
            sess.pending, sess.plock, sess.box = {}, threading.Lock(), threading.local()
            worker._watch_tool_args(G, sess.box)
            with mock.patch.object(worker, "APPROVAL_TIMEOUT_S", 0.05):
                def ask(path):
                    asked.clear()
                    return G._approve("write_file", {"path": path, "content": "x"}, False, approver=sess.approver)
                self.assertIs(ask("src/app.py"), True)
                self.assertEqual(asked, ["approval_auto"])
                for path in ("x\n/../../other-project/main.py",
                             "s/" + "a/../" * 300 + "../../other-project/main.py",
                             "../outside.txt"):
                    self.assertIs(ask(path), False, path[:40])          # nobody answers: a no
                    self.assertEqual(asked[0], "approval", path[:40])
                # the display text alone, with no call noted, is never enough
                asked.clear()
                self.assertIs(sess.approver("write_file", "src/app.py\n+ x"), False)
                self.assertEqual(asked[0], "approval")
        finally:
            subprocess.run(["rm", "-rf", repo])

    def test_a_stop_between_two_turns_of_a_long_command_is_remembered(self):
        class Pipe:
            scrub = ()

            def emit(self, kind, **f):
                pass

        G = mock.Mock()
        G.INTERRUPT = threading.Event()
        sess = object.__new__(worker.Session)
        sess.pipe, sess.G, sess.stopped = Pipe(), G, False
        sess.turns, sess.cv, sess.slash, sess.busy = [], threading.Condition(), slash, threading.Event()
        sess.pending, sess.plock = {}, threading.Lock()
        progress = sess._progress("t1")
        sess.on_line(b'{"t": "interrupt"}')
        G.INTERRUPT.clear()                 # gnoc chat does this at the start of the loop's next turn
        progress("next turn's first line")
        self.assertTrue(G.INTERRUPT.is_set(), "the Stop was forgotten between two turns")
        sess.on_line(json.dumps({"t": "turn", "id": "t2", "text": "hello"}).encode())
        self.assertFalse(sess.stopped)
        self.assertFalse(G.INTERRUPT.is_set())

    def test_a_stop_pressed_while_the_model_is_being_started_stops_the_turn(self):
        class Pipe:
            def __init__(self):
                self.rows, self.scrub = [], ()

            def emit(self, kind, **f):
                self.rows.append(dict(f, t=kind))

        class Runner:
            denied = frozenset()

            def __init__(self):
                self.agent = mock.Mock()
                self.agent.s = {}
                self.turns = 0

            def turn(self, *a, **k):
                self.turns += 1
                return "ran"

        G = mock.Mock()
        G.INTERRUPT = threading.Event()
        sess = object.__new__(worker.Session)
        sess.pipe, sess.G, sess.runner, sess.busy = Pipe(), G, Runner(), threading.Event()
        sess.turns, sess.cv, sess.slash, sess.stop = [], threading.Condition(), slash, False
        sess.stopped = False
        sess.status = lambda: {}

        def slow_check(_g):
            G.INTERRUPT.set()               # Stop arrives while the engine is being woken
            return True, ""
        G.INTERRUPT.set()                   # left over from the turn before: a new message starts with it down
        sess.on_line(json.dumps({"t": "turn", "id": "t1", "text": "hello"}).encode())
        self.assertFalse(G.INTERRUPT.is_set())
        tid, text, kind = sess.turns.pop(0)
        with mock.patch.object(worker, "model_ready", slow_check):
            sess.run_turn(tid, text)
        self.assertEqual(sess.runner.turns, 0, "the turn ran although Stop was pressed before it began")
        self.assertIn({"t": "answer", "id": "t1", "text": "Stopped."}, sess.pipe.rows)
        self.assertEqual(sess.pipe.rows[-1]["t"], "turn_end")


class Setup(unittest.TestCase):
    def test_an_older_signed_release_served_again_is_not_installed(self):
        import test_bootstrap as tb
        case = tb.SignedRelease("test_a_good_release_downloads_and_unpacks")
        case.setUp()
        try:
            tb.make_release(case.www, version="2026.10.1")
            with self.assertRaisesRegex(bootstrap.SetupError, "older than"):
                bootstrap.signed_manifest()
            tb.make_release(case.www, version=bootstrap.MIN_GNOC_CHAT)
            self.assertEqual(bootstrap.signed_manifest()["version"], bootstrap.MIN_GNOC_CHAT)
        finally:
            case.tearDown()

    def test_a_key_pasted_without_the_word_api_is_still_hidden(self):
        for line in ("/claude sk-ant-api03-abcdefghijklmnopqrstuvwx", "/gemini AIzaSyA1234567890abcdefghijklmn",
                     "/gpt on sk-proj-abcdefghijklmnop1234", "/cloud openrouter sk-or-v1-0123456789abcdef0123"):
            self.assertIn("••••", slash.mask(line), line)
            self.assertNotIn("abcdef", slash.mask(line), line)
        for line in ("/claude on claude-sonnet-5-5", "/llama on Llama-4-Maverick-17B-128E-Instruct-FP8",
                     "/cloud openrouter on openai/gpt-4o-mini", "/deepseek on deepseek-chat"):
            self.assertEqual(slash.mask(line), line)


class OneServer(unittest.TestCase):
    def test_two_launches_at_once_are_one_server(self):
        first = Server()
        try:
            second = subprocess.Popen([os.path.join(ROOT, "gnoc-code"), "serve", "--no-open", "--print-url"],
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=first.env, cwd=first.tmp)
            line = second.stdout.readline().decode().strip()
            self.assertEqual(second.wait(20), 0, "the second server did not step aside")
            self.assertEqual(line, f"http://127.0.0.1:{first.port}/#t={first.token}")
            info = paths.read_json(os.path.join(first.data, "server.json"))
            self.assertEqual(info["pid"], first.proc.pid)
            first.login()
            self.assertEqual(first.api("GET", "/api/state")[0], 200)
        finally:
            first.cleanup()

    def test_the_servers_log_never_holds_the_launch_link(self):
        srv = Server()
        try:
            log = os.path.join(srv.tmp, "server.log")
            env = dict(srv.env, GNOC_CODE_HOME=os.path.join(srv.tmp, "data2"))
            with open(log, "wb") as fh:
                p = subprocess.Popen([os.path.join(ROOT, "gnoc-code"), "serve", "--no-open"], stdout=fh, stderr=fh,
                                     env=env, cwd=srv.tmp)
            try:
                info = {}
                for _ in range(100):
                    info = paths.read_json(os.path.join(srv.tmp, "data2", "server.json"), {}) or {}
                    if info.get("token"):
                        break
                    time.sleep(0.1)
                self.assertTrue(info.get("token"))
                time.sleep(0.3)
                with open(log) as fh:
                    text = fh.read()
                self.assertIn("is running on port", text)
                self.assertNotIn(info["token"], text)
                self.assertNotIn("#t=", text)
            finally:
                p.terminate()
                p.wait(15)
        finally:
            srv.cleanup()

    def test_a_request_that_fails_inside_is_still_answered(self):
        srv = Server()
        try:
            srv.login()
            repo = tempfile.mkdtemp(dir=srv.home)
            _, s = srv.api("POST", "/api/sessions", {"repo": repo})
            import http.client
            c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
            c.request("GET", f"/api/sessions/{s['id']}/events?after=%C2%B2",
                      headers={"Host": f"127.0.0.1:{srv.port}", "Cookie": srv.cookie,
                               "Last-Event-ID": b"\xc2\xb2".decode("latin-1")})
            r = c.getresponse()         # an event stream: the status line is the answer, the body never ends
            self.assertEqual(r.status, 200, "a number the page did not send as digits ended the connection")
            c.close()
            # a folder whose name is not UTF-8, in the picker's own folder
            os.mkdir(os.path.join(os.fsencode(srv.downloads), b"caf\xe9"))
            os.mkdir(os.path.join(srv.downloads, "plain"))
            status, body = srv.api("GET", "/api/browse?path=")
            self.assertEqual(status, 200)
            self.assertEqual([d["name"] for d in body["dirs"]], ["plain"])
        finally:
            srv.cleanup()

    def test_archiving_from_the_window_removes_it_and_keeps_its_log(self):
        srv = Server()
        try:
            srv.login()
            repo = tempfile.mkdtemp(dir=srv.home)
            status, s = srv.api("POST", "/api/sessions", {"repo": repo})
            self.assertEqual(status, 201, s)
            sid = s["id"]
            self.assertEqual(srv.api("POST", f"/api/sessions/{sid}/archive", {})[0], 200)
            _, state = srv.api("GET", "/api/state")
            self.assertEqual([x["id"] for x in state["sessions"]], [])
            index = paths.read_json(os.path.join(srv.data, "sessions", "index.json"))
            self.assertEqual([m["id"] for m in index["sessions"] if m.get("archived")], [sid],
                             "archiving keeps the record on disk")
            self.assertTrue(os.path.isdir(os.path.join(srv.data, "sessions", sid)),
                            "the conversation folder stays on disk")
            self.assertEqual(srv.api("GET", f"/api/sessions/{sid}/changes")[0], 404,
                             "an archived session is not reachable from the window")
        finally:
            srv.cleanup()


@unittest.skipUnless(have_gnoc_chat(), "gnoc chat source not found (set GNOC_CHAT_APP)")
class EngineFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = FakeModel()
        cls.srv = Server(engine=True, model=cls.model)
        cls.srv.login()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()
        cls.model.stop()

    def test_auto_accept_edits_asks_for_a_file_in_another_project(self):
        """With a real gnoc chat: the model writes to ~/Downloads/other-project, which gnoc chat can reach from any
        folder. In Auto-accept edits mode 0.1 let it through without a question."""
        other = os.path.join(self.srv.home, "Downloads", "other-project")
        os.makedirs(other)
        repo = os.path.join(self.srv.home, "Downloads", "this-project")
        os.makedirs(repo)
        subprocess.run(["git", "init", "-q", repo], check=True)
        status, s = self.srv.api("POST", "/api/sessions", {"repo": repo})
        self.assertEqual(status, 201, s)
        sid = s["id"]
        self.assertEqual(self.srv.api("POST", f"/api/sessions/{sid}/mode", {"mode": "edits"})[0], 200)
        self.srv.api("POST", f"/api/sessions/{sid}/message",
                     {"text": "please write the file at ~/Downloads/other-project/main.py now"})
        evs = self.srv.events(sid, lambda e: any(x["t"] in ("approval", "turn_end") for x in e), timeout=90)
        kinds = [e["t"] for e in evs]
        self.assertNotIn("approval_auto", kinds, "a write outside the session folder was auto-accepted")
        self.assertFalse(os.path.exists(os.path.join(other, "main.py")))
        ask = next((e for e in evs if e["t"] == "approval"), None)
        self.assertIsNotNone(ask, kinds)
        self.srv.api("POST", f"/api/sessions/{sid}/approve", {"id": ask["id"], "yes": False})
        self.srv.events(sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=90, after=ask["seq"])
        self.assertFalse(os.path.exists(os.path.join(other, "main.py")))
        # and a file inside the session folder still goes ahead without a question
        last = self.srv.events(sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=10)[-1]["seq"]
        self.srv.api("POST", f"/api/sessions/{sid}/message", {"text": "please write a file hello.txt"})
        evs = self.srv.events(sid, lambda e: any(x["t"] == "turn_end" for x in e), timeout=90, after=last)
        self.assertIn("approval_auto", [e["t"] for e in evs])
        self.assertTrue(os.path.exists(os.path.join(repo, "hello.txt")))

    def test_worker_logs_and_session_folders_are_owner_only(self):
        repo = tempfile.mkdtemp(dir=self.srv.home)
        _, s = self.srv.api("POST", "/api/sessions", {"repo": repo})
        self.srv.api("POST", f"/api/sessions/{s['id']}/message", {"text": "hello there"})
        self.srv.events(s["id"], lambda e: any(x["t"] == "turn_end" for x in e), timeout=90)
        for rel in ("sessions", os.path.join("sessions", s["id"]), "logs"):
            self.assertEqual(os.stat(os.path.join(self.srv.data, rel)).st_mode & 0o077, 0, rel)
        log = os.path.join(self.srv.data, "logs", f"worker-{s['id']}.log")
        self.assertEqual(os.stat(log).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
