#!/usr/bin/env python3
"""Build gnoc code's release packages into dist/.

    python3 build.py            Linux tarball, Debian package, Windows installer zip, Windows portable zip,
                                SHA256SUMS.txt, manifest.json

The builds are reproducible: entries are sorted, owners and times are fixed (SOURCE_DATE_EPOCH, default the
release date in CHANGELOG.md), and gzip carries no name or time, so the same tree gives byte-identical files
on any machine. That is what lets someone else rebuild a release and compare checksums.

Signing is deliberately not done here. manifest.json is written in the same shape as gnoc chat's, so the
operator signs it with the GreyNOC release key on the machine that holds that key, with the existing release
tooling, producing manifest.json.sig. A build machine never holds the key.

Set GNOC_CODE_MAINTAINER ("Name <email>") for the Debian package's Maintainer field before a public release.
"""
import calendar
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
# GNOC_CODE_DIST moves the output. The package tests set it to a scratch folder: building into dist/ for a test
# run wiped the SIGNED release sitting there, signatures included (2026-12-01).
DIST = os.environ.get("GNOC_CODE_DIST") or os.path.join(ROOT, "dist")
VERSION = open(os.path.join(ROOT, "VERSION"), encoding="utf-8").read().strip()
RUNTIME = ["gnoc-code", "gnoccode", "web", "VERSION", "LICENSE", "README.md", "CHANGELOG.md", "SECURITY.md",
           "PRIVACY.md", "THIRD-PARTY-NOTICES.md", "install.sh", "uninstall.sh", "gnoc-code.png", "gnoc-code.desktop"]
EXECUTABLE = {"gnoc-code", "install.sh", "uninstall.sh"}
MAINTAINER = os.environ.get("GNOC_CODE_MAINTAINER", "GreyNOC <gnoc-code@example.invalid>")


def source_date():
    if os.environ.get("SOURCE_DATE_EPOCH"):
        return int(os.environ["SOURCE_DATE_EPOCH"])
    log = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read()
    m = re.search(rf"^## {re.escape(VERSION)}, (\d{{4}}-\d{{2}}-\d{{2}})", log, re.M)
    if not m:
        sys.exit(f"CHANGELOG.md has no entry for {VERSION}")
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%d"))


EPOCH = source_date()


def runtime_files():
    """(path in the package, path on disk) for every runtime file, sorted. No caches, no tests."""
    out = []
    for item in RUNTIME:
        full = os.path.join(ROOT, item)
        if os.path.isdir(full):
            for d, dirs, files in os.walk(full):
                dirs[:] = sorted(x for x in dirs if x != "__pycache__")
                for f in sorted(files):
                    if f.endswith((".pyc", ".pyo")):
                        continue
                    p = os.path.join(d, f)
                    out.append((os.path.relpath(p, ROOT), p))
        else:
            out.append((item, full))
    return sorted(out)


def _info(name, size=0, kind=tarfile.REGTYPE, mode=0o644):
    ti = tarfile.TarInfo(name)
    ti.size, ti.type, ti.mode, ti.mtime = size, kind, mode, EPOCH
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    return ti


def _mode(rel):
    return 0o755 if os.path.basename(rel) in EXECUTABLE else 0o644


def write_tgz(path, entries):
    """entries: list of (name, bytes | None for a folder | ('link', target), mode)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data, mode in entries:
            if data is None:
                tf.addfile(_info(name + "/", kind=tarfile.DIRTYPE, mode=0o755))
            elif isinstance(data, tuple):
                ti = _info(name, kind=tarfile.SYMTYPE, mode=0o777)
                ti.linkname = data[1]
                tf.addfile(ti)
            else:
                tf.addfile(_info(name, len(data), mode=mode), io.BytesIO(data))
    with open(path, "wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0, compresslevel=9) as gz:
        gz.write(raw.getvalue())


def tree_entries(prefix, files):
    dirs, entries = set(), []
    for rel, _full in files:
        parts = (prefix + "/" + rel).split("/")
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    for d in sorted(dirs):
        entries.append((d, None, 0o755))
    for rel, full in files:
        entries.append((f"{prefix}/{rel}", open(full, "rb").read(), _mode(rel)))
    return sorted(entries, key=lambda e: e[0])


def build_tarball(files):
    name = f"gnoc-code-{VERSION}-linux.tar.gz"
    write_tgz(os.path.join(DIST, name), tree_entries(f"gnoc-code-{VERSION}", files))
    return name


def build_deb(files):
    """A Debian binary package, assembled by hand (an ar archive of debian-binary, control.tar.gz and
    data.tar.gz) so it is reproducible without dpkg's own timestamps. dpkg-deb --info checks it afterwards."""
    data = []
    for rel, full in files:
        data.append((f"opt/gnoc-code/{rel}", full))
    entries = []
    dirs = set()
    for name, _ in data:
        parts = ("./" + name).split("/")
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    extra = {
        "./usr/share/applications/gnoc-code.desktop":
            open(os.path.join(ROOT, "gnoc-code.desktop"), "rb").read(),
        "./usr/share/icons/hicolor/512x512/apps/gnoc-code.png": open(os.path.join(ROOT, "gnoc-code.png"), "rb").read(),
        "./usr/share/doc/gnoc-code/copyright": (
            "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
            "Upstream-Name: gnoc-code\nSource: https://github.com/GreyNOC\n\n"
            "Files: *\nCopyright: 2026 GreyNOC\nLicense: MIT\n " +
            "\n ".join(line if line.strip() else "." for line in license_lines()) + "\n").encode(),
        "./usr/share/doc/gnoc-code/changelog.gz": gzip.compress(
            open(os.path.join(ROOT, "CHANGELOG.md"), "rb").read(), mtime=0),
    }
    for name in extra:
        parts = name.split("/")
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    dirs.update({"./usr/bin"})
    for d in sorted(dirs):
        entries.append((d, None, 0o755))
    for name, full in data:
        entries.append(("./" + name, open(full, "rb").read(), _mode(name)))
    for name, blob in extra.items():
        entries.append((name, blob, 0o644))
    entries.append(("./usr/bin/gnoc-code", ("link", "/opt/gnoc-code/gnoc-code"), 0o777))
    entries.sort(key=lambda e: e[0])
    installed_kb = sum(len(e[1]) for e in entries if isinstance(e[1], bytes)) // 1024 + 1

    control = (f"Package: gnoc-code\nVersion: {VERSION}\nArchitecture: all\nMaintainer: {MAINTAINER}\n"
               f"Installed-Size: {installed_kb}\nDepends: python3 (>= 3.10)\nRecommends: python3-venv, git\n"
               "Section: devel\nPriority: optional\nHomepage: https://chat.grey-noc.com/gnoc-chat\n"
               "Description: desktop window for the gnoc chat AI agent\n"
               " gnoc code drives gnoc chat from a desktop window: sessions by project folder,\n"
               " tool calls as cards, and one-click approvals through gnoc chat's own approval\n"
               " engine. The first run offers to install gnoc chat's signed release.\n")
    # md5sums is the format dpkg --verify reads; it is an integrity list, not a security check
    md5 = "".join(f"{hashlib.md5(e[1], usedforsecurity=False).hexdigest()}  {e[0][2:]}\n"
                  for e in entries if isinstance(e[1], bytes))
    with tempfile.TemporaryDirectory() as tmp:
        ctl, dat = os.path.join(tmp, "control.tar.gz"), os.path.join(tmp, "data.tar.gz")
        write_tgz(ctl, [(".", None, 0o755), ("./control", control.encode(), 0o644), ("./md5sums", md5.encode(), 0o644)])
        write_tgz(dat, entries)
        name = f"gnoc-code_{VERSION}_all.deb"
        out = os.path.join(DIST, name)
        with open(out, "wb") as fh:
            fh.write(b"!<arch>\n")
            for member, blob in (("debian-binary", b"2.0\n"), ("control.tar.gz", open(ctl, "rb").read()),
                                 ("data.tar.gz", open(dat, "rb").read())):
                head = f"{member:<16}{EPOCH:<12}{0:<6}{0:<6}{'100644':<8}{len(blob):<10}`\n".encode()
                fh.write(head + blob + (b"\n" if len(blob) % 2 else b""))
    return name


def license_lines():
    return open(os.path.join(ROOT, "LICENSE"), encoding="utf-8").read().strip().splitlines()[2:]


# What "Install gnoc code.cmd" runs when it was opened from inside the zip (see that file). Plain PowerShell 5.1,
# handed over with -EncodedCommand, so no character in it needs cmd quoting.
RESCUE = r"""
$ErrorActionPreference = 'Stop'
$name = 'gnoc-code-@VERSION@-windows.zip'
$zip = $null
$places = @((Join-Path $env:USERPROFILE 'Downloads'), [Environment]::GetFolderPath('Desktop'),
            (Join-Path $env:USERPROFILE 'OneDrive\Downloads'), (Join-Path $env:USERPROFILE 'OneDrive\Desktop'))
foreach ($dir in $places) {
  $p = Join-Path $dir $name
  if (Test-Path -LiteralPath $p) { $zip = Get-Item -LiteralPath $p; break }
}
if (-not $zip) { Write-Host "  $name is not in Downloads or on the Desktop, so extract it by hand as above."; exit 1 }
$a = Read-Host "  Found $($zip.FullName). Extract it there and start the installer? [Y/n]"
if ($a -ne '' -and $a -notmatch '^(y|yes)$') { exit 1 }
Expand-Archive -LiteralPath $zip.FullName -DestinationPath $zip.DirectoryName -Force
$ps1 = Join-Path $zip.DirectoryName 'gnoc-code-@VERSION@-windows\install-windows.ps1'
Write-Host "  Extracted to $(Split-Path -Parent $ps1)"
Write-Host ''
& $ps1 -FromCmd
exit $LASTEXITCODE
"""


def install_cmd():
    import base64
    rescue = RESCUE.replace("@VERSION@", VERSION).strip()
    encoded = base64.b64encode(rescue.encode("utf-16-le")).decode("ascii")
    text = open(os.path.join(ROOT, "windows", "Install gnoc code.cmd"), encoding="utf-8").read()
    return text.replace("@VERSION@", VERSION).replace("@RESCUE@", encoded)


def _crlf(text):
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def find_makensis():
    """makensis (NSIS 3), which builds the Windows setup program: MAKENSIS, the PATH, or a copy unpacked for one
    user in ~/.local/opt/nsis (the nsis and nsis-common packages, extracted with dpkg -x; no root needed).
    Returns (program, NSISDIR or None), or None when there is none."""
    explicit = os.environ.get("MAKENSIS")
    if explicit and os.path.isfile(explicit):
        return explicit, os.environ.get("NSISDIR")
    exe = shutil.which("makensis")
    if exe:
        return exe, os.environ.get("NSISDIR")
    local = os.path.expanduser("~/.local/opt/nsis")
    exe = os.path.join(local, "usr", "bin", "makensis")
    if os.path.isfile(exe):
        return exe, os.path.join(local, "usr", "share", "nsis")
    return None


def windows_payload(tarball):
    """The files both Windows installers carry: (name, bytes), sorted."""
    win = os.path.join(ROOT, "windows")
    readme = (f"gnoc code {VERSION} for Windows 10 and 11\n\n"
              "1. Right-click the zip and choose Extract All (if you have not already).\n"
              "2. Double-click \"Install gnoc code.cmd\" in the extracted folder.\n"
              "3. Open \"gnoc code\" from the Start menu.\n\n"
              "gnoc code runs inside WSL (Windows Subsystem for Linux). If WSL is not set up yet, the installer\n"
              "offers to install it with Ubuntu; Windows then needs a restart, and you run the installer again.\n\n"
              "Uninstall: Settings > Apps > gnoc code > Uninstall.\n"
              "README.md has everything else, including how gnoc code keeps you safe.\n")
    return sorted([
        ("Install gnoc code.cmd", _crlf(install_cmd())),
        ("install-windows.ps1", _crlf(open(os.path.join(win, "install-windows.ps1")).read())),
        ("gnoc-code.ps1", _crlf(open(os.path.join(win, "gnoc-code.ps1")).read())),
        ("uninstall-windows.ps1", _crlf(open(os.path.join(win, "uninstall-windows.ps1")).read())),
        ("install-in-wsl.sh", open(os.path.join(win, "install-in-wsl.sh"), "rb").read()),   # runs in Linux: LF
        ("prepare-wsl.sh", open(os.path.join(win, "prepare-wsl.sh"), "rb").read()),         # runs in Linux: LF
        ("gnoc-code.ico", open(os.path.join(ROOT, "web", "owl.ico"), "rb").read()),
        ("VERSION", (VERSION + "\n").encode()),
        ("LICENSE.txt", _crlf(open(os.path.join(ROOT, "LICENSE")).read())),
        ("README-Windows.txt", _crlf(readme)),
        ("README.md", open(os.path.join(ROOT, "README.md"), "rb").read()),
        (tarball, open(os.path.join(DIST, tarball), "rb").read()),
    ])


def build_setup(tarball):
    """gnoc-code-<version>-windows-setup.exe: one file, double-click. The same payload as the zip, run by an
    NSIS program (windows/setup.nsi) that shows no console. Skipped, with a line saying so, where makensis is
    not installed: the other packages do not depend on it."""
    found = find_makensis()
    if not found:
        print("no makensis: gnoc-code-setup.exe was NOT built (apt install nsis, or see find_makensis in build.py)",
              file=sys.stderr)
        return None
    makensis, nsisdir = found
    name = f"gnoc-code-{VERSION}-windows-setup.exe"
    with tempfile.TemporaryDirectory() as tmp:
        payload = os.path.join(tmp, "payload")
        os.makedirs(payload)
        for fname, blob in windows_payload(tarball):
            p = os.path.join(payload, fname)
            with open(p, "wb") as fh:
                fh.write(blob)
            os.utime(p, (EPOCH, EPOCH))          # the files' times go into the installer: fixed, like the rest
        os.utime(payload, (EPOCH, EPOCH))
        env = dict(os.environ, SOURCE_DATE_EPOCH=str(EPOCH), TZ="UTC", LC_ALL="C")
        if nsisdir:
            env["NSISDIR"] = nsisdir
        done = subprocess.run([makensis, "-V2", "-NOCD", f"-DVERSION={VERSION}", f"-DPAYLOAD={payload}",
                               f"-DOUTFILE={os.path.join(DIST, name)}", os.path.join(ROOT, "windows", "setup.nsi")],
                              env=env, cwd=tmp, capture_output=True, text=True)
        if done.returncode != 0:
            sys.exit("makensis failed:\n" + done.stdout[-3000:] + done.stderr[-2000:])
    return name


def build_windows(tarball):
    name = f"gnoc-code-{VERSION}-windows.zip"
    top = f"gnoc-code-{VERSION}-windows"
    items = windows_payload(tarball)
    stamp = time.gmtime(EPOCH)[:6]
    with zipfile.ZipFile(os.path.join(DIST, name), "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for fname, blob in sorted(items):
            zi = zipfile.ZipInfo(f"{top}/{fname}", date_time=stamp)
            zi.external_attr = (stat.S_IFREG | 0o644) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3
            zf.writestr(zi, blob)
    return name


# The portable zip runs gnoc code from its own "app" folder, through WSL, and installs nothing on the Windows side.
# The Linux installer's files have no use there.
PORTABLE_SKIP = {"install.sh", "uninstall.sh", "gnoc-code.desktop", "gnoc-code.png"}


def build_portable(files):
    name = f"gnoc-code-{VERSION}-windows-portable.zip"
    win = os.path.join(ROOT, "windows")
    top = f"gnoc-code-{VERSION}-windows-portable"
    readme = (f"gnoc code {VERSION} for Windows 10 and 11, portable\n\n"
              "1. Right-click the zip and choose Extract All (if you have not already).\n"
              "2. Double-click \"gnoc code.cmd\" in the extracted folder.\n\n"
              "Nothing is installed on Windows: no Start menu entry, no registry key, no files outside this\n"
              "folder. Keep the folder wherever you like (a path under C:\\Users works best) and open gnoc code\n"
              "from it each time.\n\n"
              "gnoc code runs inside WSL (Windows Subsystem for Linux), where gnoc chat runs. The portable\n"
              "package does not install WSL. If WSL is not set up, open PowerShell and run\n"
              "    wsl --install -d Ubuntu\n"
              "then restart Windows and open Ubuntu once from the Start menu. (The installer package,\n"
              f"gnoc-code-{VERSION}-windows.zip, does this for you.) Python 3.10 or newer is needed inside WSL;\n"
              "Ubuntu 22.04 and newer have it.\n\n"
              "The first time it opens, gnoc code's setup runs in a window and asks before it installs anything\n"
              "inside WSL (gnoc chat, if it is not there yet).\n\n"
              "What it keeps, all inside WSL and none of it in this folder: your sessions, in\n"
              "~/.local/share/gnoc-code. This folder holds only launcher-log.txt and distro.txt (the WSL\n"
              "distribution it uses).\n\n"
              "To remove it: delete this folder. To delete your sessions too, run in PowerShell\n"
              "    wsl rm -rf ~/.local/share/gnoc-code\n\n"
              "app\\README.md has everything else, including how gnoc code keeps you safe.\n")
    cmd = open(os.path.join(win, "gnoc code portable.cmd"), encoding="utf-8").read().replace("@VERSION@", VERSION)
    items = [
        ("gnoc code.cmd", _crlf(cmd), 0o644),
        ("gnoc-code.ps1", _crlf(open(os.path.join(win, "gnoc-code.ps1")).read()), 0o644),
        ("gnoc-code.ico", open(os.path.join(ROOT, "web", "owl.ico"), "rb").read(), 0o644),
        ("VERSION", (VERSION + "\n").encode(), 0o644),
        ("LICENSE.txt", _crlf(open(os.path.join(ROOT, "LICENSE")).read()), 0o644),
        ("README-Portable.txt", _crlf(readme), 0o644),
    ]
    # the app itself runs in Linux: every byte as it is in the Linux package, LF line ends included
    for rel, full in files:
        if rel in PORTABLE_SKIP:
            continue
        items.append((f"app/{rel}", open(full, "rb").read(), _mode(rel)))
    stamp = time.gmtime(EPOCH)[:6]
    with zipfile.ZipFile(os.path.join(DIST, name), "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for fname, blob, mode in sorted(items):
            zi = zipfile.ZipInfo(f"{top}/{fname}", date_time=stamp)
            zi.external_attr = (stat.S_IFREG | mode) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3
            zf.writestr(zi, blob)
    return name


def main():
    if os.path.isdir(DIST):
        shutil.rmtree(DIST)
    os.makedirs(DIST)
    files = runtime_files()
    tarball = build_tarball(files)
    deb = build_deb(files)
    win = build_windows(tarball)
    portable = build_portable(files)
    setup = build_setup(tarball)
    manifest = {"name": "gnoc-code", "version": VERSION, "built": time.strftime("%Y-%m-%d", time.gmtime(EPOCH)),
                "files": {}}
    sums = []
    packages = [("linux", tarball), ("deb", deb), ("windows", win), ("windows-portable", portable)]
    if setup:
        packages.append(("windows-setup", setup))
    for kind, fname in packages:
        blob = open(os.path.join(DIST, fname), "rb").read()
        digest = hashlib.sha256(blob).hexdigest()
        manifest["files"][kind] = {"file": fname, "bytes": len(blob), "sha256": digest}
        sums.append(f"{digest}  {fname}\n")
    with open(os.path.join(DIST, "SHA256SUMS.txt"), "w", encoding="utf-8") as fh:
        fh.writelines(sorted(sums, key=lambda line: line.split()[1]))
    with open(os.path.join(DIST, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1, sort_keys=True)
        fh.write("\n")
    if shutil.which("dpkg-deb"):
        subprocess.run(["dpkg-deb", "--info", os.path.join(DIST, deb)], check=True, stdout=subprocess.DEVNULL)
    for line in sums:
        print(line, end="")


if __name__ == "__main__":
    main()
