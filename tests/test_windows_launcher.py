"""The Windows launcher (windows/gnoc-code.ps1), run for real under PowerShell 7 with a stand-in wsl.exe.

It cannot prove what only Windows can (Windows PowerShell 5.1's own quirks, Edge, the real wsl.exe: the static rules
in test_windows_scripts.py are for those). It does prove the launcher's own logic end to end: which Linux command
it builds, in installed and in portable mode, that the command really starts a gnoc code server from the portable
folder, that the link reaches the browser, and what it refuses. Skipped where PowerShell 7 (pwsh) is not installed;
GitHub's Ubuntu runners have it.
"""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
import urllib.request
import zipfile

from helpers import ROOT

VERSION = open(os.path.join(ROOT, "VERSION")).read().strip()


def built(name):
    """A package from the SCRATCH build the package tests share (never the repository's dist/, which holds the
    signed release), built once on first use."""
    import test_packages
    path = os.path.join(test_packages.DIST, name)
    if not os.path.isfile(path):
        test_packages.build()
    return path
PWSH = os.environ.get("PWSH") or shutil.which("pwsh")

# wsl.exe, as far as the launcher uses it. `-d NAME` must be the bare name: the real wsl.exe keeps quotes as part
# of the name and fails, which is what stopped 0.1.1 on a real PC, so the stand-in fails the same way.
FAKE_WSL = r"""#!/usr/bin/env bash
echo "wsl.exe $*" >> "$FAKE_WSL_LOG"
if [ "${1:-}" = "--list" ]; then printf 'docker-desktop\nUbuntu\n'; exit 0; fi
if [ "${1:-}" = "-d" ]; then
  [ "${2:-}" = "Ubuntu" ] || { echo "WSL_E_DISTRO_NOT_FOUND: ${2:-}" >&2; exit 255; }
  shift 2
fi
[ "${1:-}" = "--exec" ] && shift
if [ "${1:-}" = "wslpath" ]; then printf '%s\n' "${@: -1}"; exit 0; fi
exec "$@"
"""

# What the launcher expects of Windows, stood in for: the message box writes to a file, Start-Process runs wsl.exe
# lines through a shell (as CreateProcess would hand the raw line to wsl.exe) and records what it would open.
HARNESS = r"""
param([string]$Script)
Add-Type -TypeDefinition @'
namespace System.Windows {
  public static class MessageBox {
    public static int Show(string message, string title) {
      System.IO.File.AppendAllText(System.Environment.GetEnvironmentVariable("FAKE_MSGBOX"), message + "\n----\n");
      return 0;
    }
  }
}
'@
function Add-Type { }
function Start-Process {
  param([string]$FilePath, $ArgumentList, [switch]$Wait, $WindowStyle, [switch]$PassThru)
  if ($FilePath -eq 'wsl.exe') {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'bash'
    $psi.ArgumentList.Add('-c')
    $psi.ArgumentList.Add("exec wsl.exe $ArgumentList")
    $psi.UseShellExecute = $false
    $p = [System.Diagnostics.Process]::Start($psi)
    if ($Wait) { $p.WaitForExit() }
    return $p
  }
  Add-Content -LiteralPath $env:FAKE_OPENED -Value "$FilePath $ArgumentList"
}
& $Script
exit $LASTEXITCODE
"""


@unittest.skipUnless(PWSH, "PowerShell 7 (pwsh) is not installed")
class Launcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        built(f"gnoc-code-{VERSION}-windows-portable.zip")   # the scratch build, never the repository's dist/

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gnoc-code-launcher-")
        self.home = os.path.join(self.tmp, "home")
        self.data = os.path.join(self.tmp, "data")
        self.bin = os.path.join(self.tmp, "bin")
        for d in (self.home, self.data, self.bin):
            os.makedirs(d)
        wsl = os.path.join(self.bin, "wsl.exe")
        with open(wsl, "w") as fh:
            fh.write(FAKE_WSL)
        os.chmod(wsl, os.stat(wsl).st_mode | stat.S_IXUSR)
        self.harness = os.path.join(self.tmp, "harness.ps1")
        with open(self.harness, "w") as fh:
            fh.write(HARNESS)
        # a set-up gnoc code: a stand-in gnoc chat folder is enough for the launcher, which never runs a turn
        app = os.path.join(self.tmp, "gnoc-chat")
        os.makedirs(os.path.join(app, "scripts", "gnoc_gateway"))
        for rel in ("gnoc-launcher", "scripts/gnoc_agent.py", "scripts/gnoc_gateway/runner.py"):
            open(os.path.join(app, rel), "w").close()
        with open(os.path.join(self.data, "setup.json"), "w") as fh:
            json.dump({"v": 1, "gnoc_code_version": VERSION, "app": app, "python": shutil.which("python3")}, fh)
        self.env = dict(os.environ, HOME=self.home, GNOC_CODE_HOME=self.data, PATH=self.bin + os.pathsep + os.environ["PATH"],
                        FAKE_WSL_LOG=os.path.join(self.tmp, "wsl.log"), FAKE_MSGBOX=os.path.join(self.tmp, "msgbox.txt"),
                        FAKE_OPENED=os.path.join(self.tmp, "opened.txt"), GNOC_CODE_DOWNLOADS=self.tmp)
        self.env.pop("PYTHONPATH", None)

    def tearDown(self):
        info = self.read_json(os.path.join(self.data, "server.json"))
        if info.get("pid"):
            try:
                os.kill(int(info["pid"]), 15)
            except (OSError, ValueError):
                pass
            for _ in range(50):
                try:
                    os.kill(int(info["pid"]), 0)
                except OSError:
                    break
                time.sleep(0.1)
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def read_json(path):
        try:
            with open(path) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def read(self, name):
        try:
            with open(os.path.join(self.tmp, name), encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return ""

    def extract_portable(self, folder):
        dest = os.path.join(self.tmp, folder)
        with zipfile.ZipFile(built(f"gnoc-code-{VERSION}-windows-portable.zip")) as zf:
            zf.extractall(dest)
        return os.path.join(dest, f"gnoc-code-{VERSION}-windows-portable")

    def launch(self, script):
        return subprocess.run([PWSH, "-NoProfile", "-File", self.harness, script], env=self.env, capture_output=True,
                              text=True, timeout=120)

    def test_portable_runs_from_its_own_folder_and_installs_nothing(self):
        top = self.extract_portable("My Stuff (x86)")       # a space and brackets, as a real Windows path has
        r = self.launch(os.path.join(top, "gnoc-code.ps1"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.read("msgbox.txt"))
        self.assertEqual(self.read("msgbox.txt"), "", "the launcher showed an error")
        opened = self.read("opened.txt").strip()
        self.assertRegex(opened, r"^http://127\.0\.0\.1:\d+/#t=[A-Za-z0-9_-]+")
        # the server that answers is the portable folder's own copy
        info = self.read_json(os.path.join(self.data, "server.json"))
        with urllib.request.urlopen(f"http://127.0.0.1:{info['port']}/api/health", timeout=5) as resp:
            self.assertEqual(json.load(resp)["version"], VERSION)
        with open(f"/proc/{info['pid']}/cmdline", "rb") as fh:
            cmdline = fh.read().decode().split("\0")
        self.assertIn(os.path.join(top, "app"), cmdline, "the server was not started from the portable folder")
        # every wsl.exe call named the distribution it picked, bare, and that pick is remembered in the folder
        self.assertEqual(self.read(os.path.join(top, "distro.txt")).strip(), "Ubuntu")
        launches = [ln for ln in self.read("wsl.log").splitlines() if "--exec" in ln and "test -e" not in ln]
        self.assertTrue(launches)
        for ln in launches:
            self.assertTrue(ln.startswith("wsl.exe -d Ubuntu --exec "), ln)
        # nothing was installed in the Linux home: no gnoc-code command, no copy of the app (the server's log is
        # the one thing the launcher writes there, in ~/.local/share/gnoc-code/logs)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local", "bin")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local", "share", "gnoc-code-app")))
        # the launch token is in the link, never in the launcher's log
        token = opened.split("#t=")[1].split()[0]
        log = self.read(os.path.join(top, "launcher-log.txt"))
        self.assertIn("mode: portable", log)
        self.assertNotIn(token, log)

    def test_a_second_launch_reuses_the_running_server(self):
        top = self.extract_portable("gnoc")
        self.assertEqual(self.launch(os.path.join(top, "gnoc-code.ps1")).returncode, 0, self.read("msgbox.txt"))
        first = self.read_json(os.path.join(self.data, "server.json"))
        self.assertEqual(self.launch(os.path.join(top, "gnoc-code.ps1")).returncode, 0, self.read("msgbox.txt"))
        self.assertEqual(self.read_json(os.path.join(self.data, "server.json")).get("pid"), first.get("pid"))
        self.assertEqual(len(self.read("opened.txt").strip().splitlines()), 2)

    def test_portable_refuses_a_folder_it_cannot_quote(self):
        for folder in ("it's here", "cash$money"):
            top = self.extract_portable(folder)
            r = self.launch(os.path.join(top, "gnoc-code.ps1"))
            self.assertEqual(r.returncode, 1, folder)
            self.assertIn("cannot run from a folder", self.read("msgbox.txt"), folder)
            self.assertFalse(os.path.exists(os.path.join(self.data, "server.json")), "something was started anyway")
            self.assertEqual(self.read("opened.txt"), "")
            os.remove(os.path.join(self.tmp, "msgbox.txt"))

    def test_installed_mode_still_uses_the_command_in_the_home_folder(self):
        """The installer's layout: the script alone in a folder with distro.txt, gnoc code at ~/.local/bin."""
        dest = os.path.join(self.tmp, "Programs", "gnoc-code")
        os.makedirs(dest)
        shutil.copy(os.path.join(ROOT, "windows", "gnoc-code.ps1"), dest)
        with open(os.path.join(dest, "distro.txt"), "w") as fh:
            fh.write("Ubuntu\n")
        os.makedirs(os.path.join(self.home, ".local", "bin"))
        os.symlink(os.path.join(ROOT, "gnoc-code"), os.path.join(self.home, ".local", "bin", "gnoc-code"))
        r = self.launch(os.path.join(dest, "gnoc-code.ps1"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.read("msgbox.txt"))
        self.assertRegex(self.read("opened.txt").strip(), r"^http://127\.0\.0\.1:\d+/#t=")
        self.assertIn("mode: installed", self.read(os.path.join(dest, "launcher-log.txt")))
        # (the stand-in's shell has already put the home folder in place of $HOME by the time it logs the line)
        self.assertIn(os.path.join(self.home, ".local/bin/gnoc-code") + " serve", self.read("wsl.log"))
        self.assertNotIn("sh '", self.read("wsl.log"))


if __name__ == "__main__":
    unittest.main()
