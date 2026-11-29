"""New session folders: a name goes in Downloads, an empty box makes a dated folder there, a full path that is not
there is created only after the person says yes, and nothing is ever created in a system folder."""
import os
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gnoccode import paths, sessions  # noqa: E402

from helpers import Server  # noqa: E402


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server()
        cls.srv.login()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()

    def post(self, body):
        return self.srv.api("POST", "/api/sessions", body)

    def test_state_says_where_downloads_is(self):
        st, state = self.srv.api("GET", "/api/state")
        self.assertEqual(state["downloads"], self.srv.downloads)

    def test_a_name_is_made_in_downloads(self):
        st, s = self.post({"repo": "my site"})
        self.assertEqual(st, 201, s)
        self.assertEqual(s["repo"], os.path.join(self.srv.downloads, "my site"))
        self.assertTrue(os.path.isdir(s["repo"]))
        self.assertTrue(s["created_folder"])
        st, again = self.post({"repo": "my site"})            # there now: opened, not made again
        self.assertEqual(st, 201)
        self.assertEqual(again["repo"], s["repo"])
        self.assertFalse(again["created_folder"])

    def test_an_empty_box_makes_a_dated_folder(self):
        st, a = self.post({"repo": ""})
        st2, b = self.post({})
        self.assertEqual((st, st2), (201, 201), (a, b))
        for s in (a, b):
            self.assertEqual(os.path.dirname(s["repo"]), self.srv.downloads)
            self.assertRegex(os.path.basename(s["repo"]), r"^gnoc-\d{4}-\d\d-\d\d-\d{4}(-\d+)?$")
            self.assertTrue(os.path.isdir(s["repo"]))
        self.assertNotEqual(a["repo"], b["repo"], "two empty boxes in one minute share a folder")

    def test_a_missing_full_path_is_created_only_on_yes(self):
        target = os.path.join(self.srv.home, "work", "new-app")
        st, err = self.post({"repo": target})
        self.assertEqual(st, 409)
        self.assertEqual(err["missing"], target)
        self.assertFalse(os.path.exists(os.path.join(self.srv.home, "work")), "created before the yes")
        st, s = self.post({"repo": target, "create": True})
        self.assertEqual(st, 201, s)
        self.assertEqual(s["repo"], os.path.realpath(target))
        self.assertTrue(os.path.isdir(target))
        self.assertTrue(s["created_folder"])

    def test_create_must_be_exactly_true(self):
        target = os.path.join(self.srv.home, "truthy")
        for v in ("yes", 1, "true", [True]):
            st, err = self.post({"repo": target, "create": v})
            self.assertEqual(st, 409, v)
        self.assertFalse(os.path.exists(target))

    def test_never_in_a_system_folder(self):
        for target in ("/etc/gnoc-code-test", "/usr/local/gnoc-code-test", "/proc/x", "/mnt/gnoc-code-test"):
            st, err = self.post({"repo": target, "create": True})
            self.assertEqual(st, 409, (target, err))
            self.assertFalse(os.path.exists(target), target)

    def test_a_symlink_cannot_steer_a_new_folder_into_a_system_folder(self):
        link = os.path.join(self.srv.home, "to-etc")
        os.symlink("/etc", link)
        st, err = self.post({"repo": os.path.join(link, "gnoc-code-test"), "create": True})
        self.assertEqual(st, 409, err)
        self.assertFalse(os.path.exists("/etc/gnoc-code-test"))

    def test_bad_names_are_refused(self):
        # (spaces around a name are trimmed like any text box; a trailing dot is kept, and refused)
        for name in ("..", ".", "a<b", 'a"b', "a|b", "a?b", "a*b", "a:b", "tab\there", "ends.", "x" * 101):
            st, err = self.post({"repo": name})
            self.assertEqual(st, 409, (name, err))
        made = os.listdir(self.srv.downloads)
        self.assertFalse([n for n in made if any(c in n for c in '<>:"|?*\t') or n.endswith(".")], made)

    def test_a_file_in_the_way(self):
        f = os.path.join(self.srv.home, "a-file")
        open(f, "w").close()
        self.assertEqual(self.post({"repo": f})[0], 409)
        self.assertEqual(self.post({"repo": os.path.join(f, "sub"), "create": True})[0], 409)

    def test_not_too_many_new_levels(self):
        deep = os.path.join(self.srv.home, "a", "b", "c", "d", "e")
        st, err = self.post({"repo": deep, "create": True})
        self.assertEqual(st, 409, err)
        self.assertFalse(os.path.exists(os.path.join(self.srv.home, "a")))
        ok = os.path.join(self.srv.home, "a", "b", "c", "d")
        self.assertEqual(self.post({"repo": ok, "create": True})[0], 201)

    def test_a_relative_path_is_refused(self):
        st, err = self.post({"repo": "sub/dir", "create": True})
        self.assertEqual(st, 409, err)
        self.assertNotIn("missing", err)

    def test_the_preview_creates_nothing(self):
        target = os.path.join(self.srv.home, "preview-only")
        q = "/api/folder?path="
        self.assertEqual(self.srv.api("GET", q + urllib.parse.quote(target)),
                         (200, {"action": "ask", "path": target}))
        self.assertEqual(self.srv.api("GET", q + "just%20a%20name")[1],
                         {"action": "make", "path": os.path.join(self.srv.downloads, "just a name")})
        st, empty = self.srv.api("GET", q)
        self.assertEqual(empty["action"], "make")
        self.assertEqual(os.path.dirname(empty["path"]), self.srv.downloads)
        st, bad = self.srv.api("GET", q + "a%3Fb")
        self.assertEqual((st, bad["action"]), (200, "error"))
        st, sysf = self.srv.api("GET", q + "%2Fetc%2Fx")
        self.assertEqual(sysf["action"], "error")
        self.assertEqual(self.srv.api("GET", q + urllib.parse.quote(self.srv.home))[1],
                         {"action": "open", "path": os.path.realpath(self.srv.home)})
        self.assertFalse(os.path.exists(target))
        self.assertFalse(os.path.exists(os.path.join(self.srv.downloads, "just a name")))

    def test_the_preview_needs_the_sign_in(self):
        r, payload = self.srv.raw("GET", "/api/folder?path=%2Fetc")
        self.assertEqual(r.status, 401)

    def test_a_non_string_is_refused(self):
        for v in (5, ["x"], {"a": 1}):
            self.assertEqual(self.post({"repo": v})[0], 409, v)


class Browse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server()
        cls.srv.login()
        cls.root = os.path.join(cls.srv.home, "code")
        for d in ("beta", "Alpha", ".hidden", "repo/.git", "repo/src"):
            os.makedirs(os.path.join(cls.root, d))
        open(os.path.join(cls.root, "notes.txt"), "w").close()

    @classmethod
    def tearDownClass(cls):
        cls.srv.cleanup()

    def get(self, path):
        st, r = self.srv.api("GET", "/api/browse?path=" + urllib.parse.quote(path))
        self.assertEqual(st, 200)
        return r

    def test_folders_only_sorted_no_hidden(self):
        r = self.get(self.root)
        self.assertEqual(r["path"], os.path.realpath(self.root))
        self.assertEqual([d["name"] for d in r["dirs"]], ["Alpha", "beta", "repo"])
        self.assertEqual([d["git"] for d in r["dirs"]], [False, False, True])
        self.assertEqual(r["parent"], os.path.realpath(self.srv.home))
        self.assertTrue(r["selectable"])
        self.assertFalse(r["git"])
        self.assertTrue(self.get(os.path.join(self.root, "repo"))["git"])
        self.assertEqual(r["crumbs"][0], {"name": "/", "path": "/"})
        self.assertEqual(r["crumbs"][-1], {"name": "code", "path": os.path.realpath(self.root)})

    def test_empty_means_downloads_and_places_are_there(self):
        r = self.get("")
        self.assertEqual(r["path"], os.path.realpath(self.srv.downloads))
        names = [p["name"] for p in r["places"]]
        self.assertEqual(names[0], "Downloads")
        self.assertIn("Home", names)

    def test_system_folders_can_be_looked_into_not_picked(self):
        r = self.get("/etc")
        self.assertFalse(r["selectable"])
        self.assertTrue(self.get(self.srv.home)["selectable"])

    def test_errors_are_said_not_failed(self):
        r = self.get(os.path.join(self.root, "nope"))
        self.assertIn("does not exist", r["error"])
        self.assertIn("places", r)
        self.assertIn("error", self.get(os.path.join(self.root, "notes.txt")))
        self.assertIn("error", self.get("relative/path"))

    def test_a_big_folder_is_capped(self):
        big = os.path.join(self.srv.home, "big")
        for i in range(505):
            os.makedirs(os.path.join(big, f"d{i:03}"))
        r = self.get(big)
        self.assertEqual(len(r["dirs"]), 500)
        self.assertTrue(r["more"])

    def test_needs_the_sign_in(self):
        r, _ = self.srv.raw("GET", "/api/browse?path=%2F")
        self.assertEqual(r.status, 401)


class Crumbs(unittest.TestCase):
    def test_a_windows_drive_reads_as_a_drive(self):
        with mock.patch.object(paths, "on_wsl", return_value=True):
            self.assertEqual(sessions._crumbs("/mnt/c/Users/me"), [
                {"name": "C:", "path": "/mnt/c"}, {"name": "Users", "path": "/mnt/c/Users"},
                {"name": "me", "path": "/mnt/c/Users/me"}])
        with mock.patch.object(paths, "on_wsl", return_value=False):
            self.assertEqual(sessions._crumbs("/mnt/c")[0], {"name": "/", "path": "/"})


class Downloads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_override(self):
        with mock.patch.dict(os.environ, {"GNOC_CODE_DOWNLOADS": self.tmp}):
            self.assertEqual(paths.downloads_dir(), self.tmp)

    def test_xdg_user_dirs(self):
        cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(cfg)
        with open(os.path.join(cfg, "user-dirs.dirs"), "w") as fh:
            fh.write('# comment\nXDG_DESKTOP_DIR="$HOME/Desktop"\nXDG_DOWNLOAD_DIR="$HOME/Telechargements"\n')
        with mock.patch.dict(os.environ, {"HOME": self.tmp, "XDG_CONFIG_HOME": cfg}):
            self.assertEqual(paths._xdg_downloads(), os.path.join(self.tmp, "Telechargements"))
        with mock.patch.dict(os.environ, {"HOME": self.tmp, "XDG_CONFIG_HOME": os.path.join(self.tmp, "none")}):
            self.assertEqual(paths._xdg_downloads(), os.path.join(self.tmp, "Downloads"))

    def test_windows_paths_convert_only_for_a_mounted_drive(self):
        mnt = os.path.join(self.tmp, "mnt")
        os.makedirs(os.path.join(mnt, "c"))
        self.assertEqual(paths.windows_to_wsl(r"C:\Users\me\Downloads\x", mnt), os.path.join(mnt, "c/Users/me/Downloads/x"))
        self.assertEqual(paths.windows_to_wsl("c:/Users/me", mnt), os.path.join(mnt, "c/Users/me"))
        self.assertIsNone(paths.windows_to_wsl(r"D:\data", mnt))           # not mounted
        self.assertIsNone(paths.windows_to_wsl(r"\\server\share\x", mnt))
        self.assertIsNone(paths.windows_to_wsl("/home/me", mnt))
        self.assertIsNone(paths.windows_to_wsl("my-project", mnt))

    def test_windows_downloads_without_interop(self):
        mnt = os.path.join(self.tmp, "mnt")
        users = os.path.join(mnt, "c", "Users")
        for u in ("Public", "Default", "alex"):
            os.makedirs(os.path.join(users, u, "Downloads"))
        with mock.patch.object(paths, "WINDOWS_PS", "/nonexistent/powershell.exe"):
            self.assertEqual(paths._windows_downloads(mnt, user="someone-else"), os.path.join(users, "alex", "Downloads"))
            os.makedirs(os.path.join(users, "other", "Downloads"))
            self.assertIsNone(paths._windows_downloads(mnt, user="someone-else"), "two people: no guess")
            self.assertEqual(paths._windows_downloads(mnt, user="other"), os.path.join(users, "other", "Downloads"))


class WslNames(unittest.TestCase):
    def test_a_windows_path_is_used_on_wsl(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "proj")
            with mock.patch.object(paths, "on_wsl", return_value=True), \
                    mock.patch.object(paths, "windows_to_wsl", return_value=target):
                real, made = sessions.resolve_folder(r"C:\Users\me\proj", create=True)
            self.assertEqual((real, made), (os.path.realpath(target), True))


if __name__ == "__main__":
    unittest.main()
