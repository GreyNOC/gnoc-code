"""The release packages: reproducible, complete, nothing extra, and they install and uninstall cleanly."""
import hashlib
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile

from helpers import ROOT

VERSION = open(os.path.join(ROOT, "VERSION")).read().strip()
DIST = os.path.join(ROOT, "dist")


def build():
    subprocess.run(["python3", os.path.join(ROOT, "build.py")], check=True, stdout=subprocess.DEVNULL, cwd=ROOT)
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
