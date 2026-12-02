"""The release packages: reproducible, complete, nothing extra, and they install and uninstall cleanly."""
import atexit
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

from helpers import ROOT

VERSION = open(os.path.join(ROOT, "VERSION")).read().strip()
# A scratch folder, never the repo's dist/: that is where the signed release lives, and a test build there
# deleted it, signatures and all (2026-12-01). build.py reads GNOC_CODE_DIST.
DIST = tempfile.mkdtemp(prefix="gnoc-code-test-dist-")
atexit.register(shutil.rmtree, DIST, ignore_errors=True)
os.environ["GNOC_CODE_DIST"] = DIST
sys.path.insert(0, ROOT)
import build as build_module  # noqa: E402


def build():
    subprocess.run(["python3", os.path.join(ROOT, "build.py")], check=True, stdout=subprocess.DEVNULL, cwd=ROOT,
                   env=dict(os.environ, GNOC_CODE_DIST=DIST))
    return {f: hashlib.sha256(open(os.path.join(DIST, f), "rb").read()).hexdigest() for f in sorted(os.listdir(DIST))}


class Packages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.first = build()
        cls.second = build()

    def test_reproducible(self):
        self.assertEqual(self.first, self.second)

    def test_checksums_file_matches(self):
        for line in open(os.path.join(DIST, "SHA256SUMS.txt")):
            digest, name = line.split()
            self.assertEqual(self.second[name], digest, name)

    def test_tarball_contents(self):
        with tarfile.open(os.path.join(DIST, f"gnoc-code-{VERSION}-linux.tar.gz")) as tf:
            names = tf.getnames()
            top = {n.split("/")[0] for n in names}
            self.assertEqual(top, {f"gnoc-code-{VERSION}"})
            for must in ("gnoc-code", "install.sh", "uninstall.sh", "gnoccode/worker.py", "web/app.js", "LICENSE"):
                self.assertIn(f"gnoc-code-{VERSION}/{must}", names)
            for n in names:
                self.assertNotIn("__pycache__", n)
                self.assertNotIn("/tests/", n)
                self.assertFalse(n.endswith(".pyc"))
            for m in tf.getmembers():
                self.assertTrue(m.isfile() or m.isdir(), m.name)
                self.assertEqual((m.uid, m.gid), (0, 0))
                if os.path.basename(m.name) in ("gnoc-code", "install.sh", "uninstall.sh"):
                    self.assertEqual(m.mode, 0o755, m.name)

    def test_windows_zip(self):
        with zipfile.ZipFile(os.path.join(DIST, f"gnoc-code-{VERSION}-windows.zip")) as zf:
            names = {n.split("/", 1)[1] for n in zf.namelist()}
            for must in ("Install gnoc code.cmd", "install-windows.ps1", "gnoc-code.ps1", "uninstall-windows.ps1",
                         "install-in-wsl.sh", "gnoc-code.ico", f"gnoc-code-{VERSION}-linux.tar.gz"):
                self.assertIn(must, names)
            top = f"gnoc-code-{VERSION}-windows/"
            ps1 = zf.read(top + "install-windows.ps1")
            self.assertIn(b"\r\n", ps1)
            self.assertNotIn(b"\r\r\n", ps1)
            self.assertNotIn(b"\r\n", zf.read(top + "install-in-wsl.sh"), "a script run by bash must keep LF")
            inner = zf.read(top + f"gnoc-code-{VERSION}-linux.tar.gz")
            self.assertEqual(hashlib.sha256(inner).hexdigest(), self.second[f"gnoc-code-{VERSION}-linux.tar.gz"])

    def test_windows_portable_zip(self):
        """The portable package: the launcher beside an "app" folder that is the Linux package's own files, byte
        for byte (LF line ends: it runs in Linux), and it runs from a path with a space in it."""
        top = f"gnoc-code-{VERSION}-windows-portable/"
        with zipfile.ZipFile(os.path.join(DIST, f"gnoc-code-{VERSION}-windows-portable.zip")) as zf:
            names = set(zf.namelist())
            for must in ("gnoc code.cmd", "gnoc-code.ps1", "gnoc-code.ico", "README-Portable.txt", "LICENSE.txt",
                         "VERSION", "app/gnoc-code", "app/gnoccode/worker.py", "app/gnoccode/slash.py",
                         "app/web/app.js", "app/VERSION"):
                self.assertIn(top + must, names)
            for n in names:
                self.assertTrue(n.startswith(top), n)
                self.assertNotIn("__pycache__", n)
                self.assertNotIn("install", n.lower(), "the portable package installs nothing")
            cmd = zf.read(top + "gnoc code.cmd")
            self.assertIn(b"\r\n", cmd)
            self.assertNotIn(b"@VERSION@", cmd)
            self.assertIn(b"\r\n", zf.read(top + "gnoc-code.ps1"))
            with tarfile.open(os.path.join(DIST, f"gnoc-code-{VERSION}-linux.tar.gz")) as tf:
                for rel in ("gnoc-code", "gnoccode/server.py", "gnoccode/worker.py", "web/app.js", "web/index.html"):
                    want = tf.extractfile(f"gnoc-code-{VERSION}/{rel}").read()
                    self.assertEqual(zf.read(top + "app/" + rel), want, rel)
                    self.assertNotIn(b"\r\n", want)
            with tempfile.TemporaryDirectory() as d:
                where = os.path.join(d, "My Folder (1)")
                zf.extractall(where)
                app = os.path.join(where, top, "app", "gnoc-code")
                # unzip drops the mode bits, as a Windows drive under WSL has none worth trusting: run it with sh
                out = subprocess.run(["sh", app, "version"], capture_output=True, text=True)
                self.assertEqual(out.stdout.strip(), VERSION, out.stderr)

    @unittest.skipUnless(build_module.find_makensis(), "makensis (NSIS) is not installed")
    def test_windows_setup_program(self):
        """One file, built from the same payload as the zip, the same bytes on every build, and it never asks for
        administrator rights itself (only Windows' own WSL install does)."""
        exe = os.path.join(DIST, f"gnoc-code-{VERSION}-windows-setup.exe")
        blob = open(exe, "rb").read()
        self.assertEqual(blob[:2], b"MZ")
        self.assertIn(b"Nullsoft", blob)
        self.assertIn(b'level="asInvoker"', blob, "the setup program must not ask for administrator rights")
        self.assertNotIn(b'level="requireAdministrator"', blob)
        self.assertLess(len(blob), 4 << 20)
        nsi = open(os.path.join(ROOT, "windows", "setup.nsi"), encoding="ascii").read()
        self.assertIn("RequestExecutionLevel user", nsi)
        self.assertIn('install-windows.ps1" -Unattended', nsi)
        self.assertIn("nsExec::ExecToLog", nsi, "the installer's output shows in the progress pane, not a console")
        self.assertIn('"--install -d Ubuntu --no-launch"', nsi)
        self.assertIn("RunOnce", nsi, "setup carries on by itself after the restart WSL may need")
        self.assertIn("MB_YESNO", nsi, "installing WSL is asked first")
        # every file the unattended installer reads is in the payload
        names = {n for n, _ in build_module.windows_payload(f"gnoc-code-{VERSION}-linux.tar.gz")}
        for must in ("install-windows.ps1", "gnoc-code.ps1", "uninstall-windows.ps1", "install-in-wsl.sh",
                     "prepare-wsl.sh", "gnoc-code.ico", "VERSION", f"gnoc-code-{VERSION}-linux.tar.gz"):
            self.assertIn(must, names)

    def test_manifest_lists_every_package(self):
        import json
        with open(os.path.join(DIST, "manifest.json")) as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["version"], VERSION)
        want = {"linux", "deb", "windows", "windows-portable"}
        if build_module.find_makensis():
            want.add("windows-setup")
        self.assertEqual(set(manifest["files"]), want)
        for row in manifest["files"].values():
            self.assertEqual(self.second[row["file"]], row["sha256"])
            self.assertEqual(os.path.getsize(os.path.join(DIST, row["file"])), row["bytes"])

    @unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb not installed")
    def test_deb(self):
        deb = os.path.join(DIST, f"gnoc-code_{VERSION}_all.deb")
        info = subprocess.run(["dpkg-deb", "--field", deb, "Package", "Version", "Depends", "Architecture"],
                              check=True, capture_output=True, text=True).stdout
        self.assertIn("Package: gnoc-code", info)
        self.assertIn(f"Version: {VERSION}", info)
        self.assertIn("python3 (>= 3.10)", info)
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["dpkg-deb", "-x", deb, d], check=True)
            self.assertEqual(os.readlink(os.path.join(d, "usr/bin/gnoc-code")), "/opt/gnoc-code/gnoc-code")
            for must in ("opt/gnoc-code/gnoccode/server.py", "usr/share/applications/gnoc-code.desktop",
                         "usr/share/icons/hicolor/512x512/apps/gnoc-code.png", "usr/share/doc/gnoc-code/copyright"):
                self.assertTrue(os.path.exists(os.path.join(d, must)), must)
            out = subprocess.run([os.path.join(d, "opt/gnoc-code/gnoc-code"), "version"], capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), VERSION)

    def test_install_and_uninstall_for_one_user(self):
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "home")
            os.makedirs(home)
            env = dict(os.environ, HOME=home, XDG_DATA_HOME=os.path.join(home, ".local/share"), SHELL="/bin/bash")
            env.pop("PYTHONPATH", None)
            with tarfile.open(os.path.join(DIST, f"gnoc-code-{VERSION}-linux.tar.gz")) as tf:
                tf.extractall(d, filter="data")
            src = os.path.join(d, f"gnoc-code-{VERSION}")
            dry = subprocess.run(["bash", os.path.join(src, "install.sh"), "--no-setup"], env=dict(env, GNOC_CODE_INSTALL_DRY_RUN="1"),
                                 capture_output=True, text=True, check=True)
            self.assertIn("[dry run]", dry.stdout)
            self.assertFalse(os.path.exists(os.path.join(home, ".local/bin/gnoc-code")), "a dry run changed the disk")
            subprocess.run(["bash", os.path.join(src, "install.sh"), "--no-setup"], env=env, capture_output=True, check=True)
            cmd = os.path.join(home, ".local/bin/gnoc-code")
            self.assertEqual(subprocess.run([cmd, "version"], env=env, capture_output=True, text=True).stdout.strip(), VERSION)
            self.assertTrue(os.path.exists(os.path.join(home, ".local/share/applications/gnoc-code.desktop")))
            self.assertIn(cmd, open(os.path.join(home, ".local/share/applications/gnoc-code.desktop")).read())
            self.assertIn("# gnoc code: add", open(os.path.join(home, ".bashrc")).read())
            # running it again changes nothing it should not, and does not add a second PATH line
            subprocess.run(["bash", os.path.join(src, "install.sh"), "--no-setup"], env=env, capture_output=True, check=True)
            self.assertEqual(open(os.path.join(home, ".bashrc")).read().count("# gnoc code: add"), 1)
            data = os.path.join(home, ".local/share/gnoc-code")
            os.makedirs(os.path.join(data, "sessions"))
            subprocess.run(["bash", os.path.join(home, ".local/share/gnoc-code-app/current/uninstall.sh")], env=env,
                           capture_output=True, check=True)
            self.assertFalse(os.path.exists(cmd))
            self.assertFalse(os.path.exists(os.path.join(home, ".local/share/gnoc-code-app")))
            self.assertTrue(os.path.isdir(os.path.join(data, "sessions")), "sessions removed without --purge")

    def test_uninstall_takes_back_what_install_added_and_touches_nothing_else(self):
        """The PATH lines come out of the shell's start-up file (and only those), sessions kept under
        GNOC_CODE_HOME are the ones --purge removes, and a pid left in server.json is not signalled unless that
        process really is a gnoc code server."""
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "home")
            data = os.path.join(d, "elsewhere", "gnoc-data")
            os.makedirs(home)
            os.makedirs(os.path.join(data, "sessions"))
            with open(os.path.join(home, ".bashrc"), "w") as fh:
                fh.write("# mine\nexport PATH=\"$HOME/tools:$PATH\"\nalias ll='ls -l'\n")
            env = dict(os.environ, HOME=home, XDG_DATA_HOME=os.path.join(home, ".local/share"), SHELL="/bin/bash",
                       GNOC_CODE_HOME=data, PATH="/usr/bin:/bin")
            env.pop("PYTHONPATH", None)
            with tarfile.open(os.path.join(DIST, f"gnoc-code-{VERSION}-linux.tar.gz")) as tf:
                tf.extractall(d, filter="data")
            src = os.path.join(d, f"gnoc-code-{VERSION}")
            subprocess.run(["bash", os.path.join(src, "install.sh"), "--no-setup"], env=env, capture_output=True, check=True)
            rc = open(os.path.join(home, ".bashrc")).read()
            self.assertIn("# gnoc code: add", rc)
            bystander = subprocess.Popen(["sleep", "60"])
            try:
                with open(os.path.join(data, "server.json"), "w") as fh:
                    fh.write(f'{{"pid": {bystander.pid}, "port": 1, "token": "x", "version": "{VERSION}"}}')
                out = subprocess.run(["bash", os.path.join(home, ".local/share/gnoc-code-app/current/uninstall.sh"),
                                      "--purge"], env=env, capture_output=True, text=True, check=True)
                self.assertIsNone(bystander.poll(), "uninstall signalled a process that is not gnoc code")
            finally:
                bystander.kill()
                bystander.wait()
            self.assertEqual(open(os.path.join(home, ".bashrc")).read(),
                             "# mine\nexport PATH=\"$HOME/tools:$PATH\"\nalias ll='ls -l'\n\n")
            self.assertFalse(os.path.exists(data), "--purge left the sessions that GNOC_CODE_HOME names")
            self.assertIn("sessions were removed", out.stdout)

    def test_the_menu_entry_launches_from_a_path_with_a_space_in_it(self):
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "my home & co")
            os.makedirs(home)
            env = dict(os.environ, HOME=home, XDG_DATA_HOME=os.path.join(home, ".local/share"), SHELL="/bin/bash")
            env.pop("PYTHONPATH", None)
            with tarfile.open(os.path.join(DIST, f"gnoc-code-{VERSION}-linux.tar.gz")) as tf:
                tf.extractall(d, filter="data")
            subprocess.run(["bash", os.path.join(d, f"gnoc-code-{VERSION}", "install.sh"), "--no-setup"], env=env,
                           capture_output=True, check=True)
            entry = open(os.path.join(home, ".local/share/applications/gnoc-code.desktop")).read()
            line = next(ln for ln in entry.splitlines() if ln.startswith("Exec="))
            self.assertEqual(line, f'Exec="{home}/.local/bin/gnoc-code"')
            self.assertEqual(entry.count("Exec="), 1)

    def test_an_upgrade_keeps_the_version_a_running_server_uses(self):
        """Older versions are pruned, but never the one a live gnoc code server is serving from."""
        with tempfile.TemporaryDirectory() as d:
            home = os.path.join(d, "home")
            lib = os.path.join(home, ".local/share/gnoc-code-app")
            data = os.path.join(home, ".local/share/gnoc-code")
            for v in ("0.0.7", "0.0.8", "0.0.9"):
                os.makedirs(os.path.join(lib, v))
            os.makedirs(data)
            env = dict(os.environ, HOME=home, XDG_DATA_HOME=os.path.join(home, ".local/share"), SHELL="/bin/bash")
            env.pop("PYTHONPATH", None)
            env.pop("GNOC_CODE_HOME", None)
            with tarfile.open(os.path.join(DIST, f"gnoc-code-{VERSION}-linux.tar.gz")) as tf:
                tf.extractall(d, filter="data")
            install = os.path.join(d, f"gnoc-code-{VERSION}", "install.sh")
            with open(os.path.join(data, "server.json"), "w") as fh:
                fh.write(f'{{"pid": {os.getpid()}, "port": 1, "token": "x", "version": "0.0.7"}}')
            subprocess.run(["bash", install, "--no-setup", "--no-desktop"], env=env, capture_output=True, check=True)
            self.assertEqual(sorted(os.listdir(lib)), sorted(["0.0.7", "0.0.9", VERSION, "current"]))
            # once that server is gone, the next install removes its version
            dead = subprocess.Popen(["true"])
            dead.wait()
            with open(os.path.join(data, "server.json"), "w") as fh:
                fh.write(f'{{"pid": {dead.pid}, "port": 1, "token": "x", "version": "0.0.7"}}')
            subprocess.run(["bash", install, "--no-setup", "--no-desktop"], env=env, capture_output=True, check=True)
            self.assertEqual(sorted(os.listdir(lib)), sorted(["0.0.9", VERSION, "current"]))


if __name__ == "__main__":
    unittest.main()
