"""Static checks on the Windows scripts. They cannot run here, so every rule a past Windows failure taught is
written down as a test: the first release's installer closed without a word on a real PC."""
import base64
import os
import re
import unittest
import zipfile

from helpers import ROOT

WIN = os.path.join(ROOT, "windows")
VERSION = open(os.path.join(ROOT, "VERSION")).read().strip()


def built(name):
    """A package from the SCRATCH build the package tests share (never the repository's dist/, which holds the
    signed release), built once on first use."""
    import test_packages
    path = os.path.join(test_packages.DIST, name)
    if not os.path.isfile(path):
        test_packages.build()
    return path
PS1 = [f for f in os.listdir(WIN) if f.endswith(".ps1")]


def read(name):
    return open(os.path.join(WIN, name), encoding="utf-8").read()


def code_lines(text):
    """Lines of PowerShell with comments and the <# #> help block removed."""
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return [ln for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def balanced(text):
    t = re.sub(r"<#.*?#>", "", text, flags=re.S)
    stack, i = [], 0
    while i < len(t):
        c = t[i]
        if c == "#":
            j = t.find("\n", i)
            i = len(t) if j == -1 else j
            continue
        if c == "'":
            j = i + 1
            while True:
                j = t.find("'", j)
                if j == -1:
                    return False
                if t[j + 1:j + 2] == "'":
                    j += 2
                    continue
                break
            i = j + 1
            continue
        if c == '"':
            j = i + 1
            while j < len(t) and t[j] != '"':
                j += 2 if t[j] == "`" else 1
            if j >= len(t):
                return False
            i = j + 1
            continue
        if c in "({[":
            stack.append(c)
        elif c in ")}]":
            if not stack or "({[".index(stack.pop()) != ")}]".index(c):
                return False
        i += 1
    return not stack


class WindowsScripts(unittest.TestCase):
    def test_ascii_only(self):
        # Windows PowerShell 5.1 reads a BOM-less file as the ANSI code page: a UTF-8 dash or quote becomes a
        # different character, and a curly quote is a string delimiter to it.
        for name in PS1 + ["Install gnoc code.cmd", "gnoc code portable.cmd", "install-in-wsl.sh", "prepare-wsl.sh",
                           "setup.nsi"]:
            open(os.path.join(WIN, name), "rb").read().decode("ascii")

    def test_brackets_and_quotes_balance(self):
        for name in PS1:
            self.assertTrue(balanced(read(name)), name)

    def test_stderr_is_only_redirected_inside_quiet(self):
        """PS 5.1 makes a redirected stderr line fatal under ErrorActionPreference Stop."""
        for name in ("install-windows.ps1", "gnoc-code.ps1"):
            hits = [ln for ln in code_lines(read(name)) if "2>" in ln]
            self.assertEqual(len(hits), 1, (name, hits))
            self.assertIn("& $Command 2>$null", hits[0])

    def test_every_wsl_call_names_the_distribution(self):
        for ln in code_lines(read("install-windows.ps1")):
            if "wsl.exe" in ln and "--exec" in ln:
                self.assertRegex(ln, r"wsl\.exe -d \$(distro|d) (-u root )?--exec", ln)
        for ln in code_lines(read("gnoc-code.ps1")) + code_lines(read("uninstall-windows.ps1")):
            if re.search(r"(&|\{) *wsl\.exe .*--exec", ln):
                self.assertIn("@wslArgs", ln, ln)

    def test_distribution_is_never_quoted_on_a_raw_command_line(self):
        """wsl.exe keeps the quotes: -d "Ubuntu" is a distribution named "Ubuntu" with them (WSL_E_DISTRO_NOT_FOUND).
        0.1.1's Start menu launcher failed that way on a real PC."""
        for name in PS1:
            for ln in code_lines(read(name)):
                self.assertNotRegex(ln, r'-d\s+`?"', (name, ln))
        ps = read("gnoc-code.ps1")
        self.assertIn('$pre = "-d $($wslArgs[1]) "', ps)
        self.assertIn("'^[A-Za-z0-9._-]+$'", ps)
        self.assertIn("'^[A-Za-z0-9._-]+$'", read("install-windows.ps1"))

    def test_launcher_keeps_a_log_and_watches_the_server(self):
        ps = read("gnoc-code.ps1")
        self.assertIn("launcher-log.txt", ps)
        self.assertIn("-PassThru", ps)
        self.assertIn("HasExited", ps)
        self.assertIn("Redact", ps)

    def test_no_double_quote_inside_an_argument_to_wsl(self):
        """PS 5.1 drops a double quote inside an argument it passes to a program."""
        for name in PS1:
            for ln in code_lines(read(name)):
                if re.search(r"(&|\{) *wsl\.exe", ln):
                    for single in re.findall(r"'([^']*)'", ln):
                        self.assertNotIn('"', single, ln)

    def test_portable_mode_never_escapes_a_path_it_only_refuses(self):
        """The portable folder's path goes inside single quotes on a bash line, inside double quotes on a Windows
        command line. The launcher refuses a path holding anything either layer would read, and builds the
        command in one place."""
        ps = read("gnoc-code.ps1")
        self.assertIn("""'[\\x00-\\x1f''"`$!\\\\]'""", ps)
        self.assertEqual(ps.count("$script:gnocCode = "), 1)
        self.assertIn("""$script:gnocCode = "sh '$got/gnoc-code'\"""", ps)
        # installed mode's command is the one constant; every use goes through the variable
        self.assertEqual(ps.count("$HOME/.local/bin/gnoc-code"), 1)
        for ln in code_lines(ps):
            if "gnoc-code setup" in ln or "serve --no-open" in ln or "url --no-start" in ln:
                self.assertIn("$gnocCode", ln, ln)
        cmd = read("gnoc code portable.cmd")
        self.assertIn('if not exist "%~dp0app\\gnoc-code" goto inzip', cmd)
        self.assertIn("-ExecutionPolicy Bypass -WindowStyle Hidden -File", cmd)
        self.assertNotIn("install", cmd.lower().replace("nothing is installed", ""))

    def test_a_sentence_from_wsl_is_never_taken_for_a_distribution(self):
        """With no distribution, `wsl --list --quiet` prints a sentence saying so. Read as a name, it sent the
        installer to "a distribution name this installer cannot use" instead of offering to install WSL."""
        ps = read("install-windows.ps1")
        self.assertIn("$listed = @(Quiet { wsl.exe --list --quiet })", ps)
        self.assertIn("if ($LASTEXITCODE -eq 0) {", ps)
        listing = ps[ps.index("$listed = @("):ps.index("if ($distros.Count -eq 0)")]
        self.assertIn("-match '^[A-Za-z0-9._-]+$'", listing)
        launcher = read("gnoc-code.ps1")
        self.assertIn("-match '^[A-Za-z0-9._-]+$' })", launcher)

    def test_a_launch_beside_another_takes_the_others_server(self):
        """Only one server runs on a data folder: a second launch's own server steps aside at once, so the
        launcher must look for the link once more before it says gnoc code did not start."""
        ps = read("gnoc-code.ps1")
        self.assertRegex(ps, r"if \(-not \$url\) \{ Start-Sleep -Milliseconds 500; \$url = Url -Loud \}\s+if \(-not \$url\) \{")
        self.assertNotIn("$null = Url -Loud", ps)

    def test_unattended_install_asks_nothing_and_says_what_happened_by_its_exit_code(self):
        """What gnoc-code-setup.exe runs. A Read-Host there would hang a window nobody can see."""
        ps = read("install-windows.ps1")
        self.assertIn("[switch]$Unattended", ps)
        self.assertIn("if ($Yes -or $Unattended) {", ps)
        self.assertIn("if (-not $FromCmd -and -not $Unattended) { Read-Host", ps)
        self.assertEqual(ps.count("Read-Host"), 2, "a new question was added: make sure -Unattended skips it")
        self.assertIn("if ($Unattended) { Finish 10 }", ps)
        self.assertIn("Finish 11", ps)
        self.assertIn("gnoc-code setup --yes", ps)
        # root is used for exactly one thing: the Linux packages the first run would ask a password for
        root_calls = [ln for ln in code_lines(ps) if "-u root" in ln]
        self.assertEqual(len(root_calls), 1, root_calls)
        self.assertIn("--exec sh $wslPrepare", root_calls[0])
        sh = read("prepare-wsl.sh")
        self.assertIn("apt-get install -y -qq $need", sh)
        self.assertNotIn("curl |", sh)
        self.assertNotIn("\r", sh)

    def test_installer_never_closes_silently(self):
        ps = read("install-windows.ps1")
        self.assertIn("Start-Transcript", ps)
        self.assertRegex(ps, r"\} catch \{\s*Fail ")
        self.assertIn("-FromCmd", read("Install gnoc code.cmd"))
        cmd = read("Install gnoc code.cmd").strip().splitlines()
        self.assertEqual(cmd[-1].strip(), "pause")

    def test_built_cmd_guards_against_running_inside_the_zip(self):
        with zipfile.ZipFile(built(f"gnoc-code-{VERSION}-windows.zip")) as zf:
            cmd = zf.read(f"gnoc-code-{VERSION}-windows/Install gnoc code.cmd").decode("ascii")
        self.assertIn('if exist "%~dp0install-windows.ps1" goto install', cmd)
        self.assertNotIn("@VERSION@", cmd)
        self.assertNotIn("@RESCUE@", cmd)
        self.assertIn("\r\n", cmd)
        encoded = re.search(r"-EncodedCommand (\S+)", cmd).group(1)
        rescue = base64.b64decode(encoded).decode("utf-16-le")
        self.assertIn(f"'gnoc-code-{VERSION}-windows.zip'", rescue)
        self.assertIn(f"gnoc-code-{VERSION}-windows\\install-windows.ps1", rescue)
        self.assertIn("Expand-Archive", rescue)
        self.assertIn("Read-Host", rescue, "it must ask before extracting")
        self.assertTrue(balanced(rescue))
        self.assertLess(len(cmd.splitlines()[-1 - 0]), 8000)
        for line in cmd.splitlines():
            self.assertLess(len(line), 8000, "cmd.exe cannot read a line this long")


if __name__ == "__main__":
    unittest.main()
