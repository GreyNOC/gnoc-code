#!/usr/bin/env python3
"""Cut a gnoc code release: build, sign, publish. One command.

    python3 release.py                      build the packages and sign the manifest (dist/)
    python3 release.py --site               ... and publish them to the download page (/gnoc-code)
    python3 release.py --site --github      ... and attach them to the GitHub release v<version>
    python3 release.py --notes "one line"   what changed, shown on the download page (signed with the rest)
    python3 release.py verify [DIR]         check a signed folder (default dist/): signatures and every hash

What it does, in order:
  1. build.py: the Linux tarball, the .deb, the Windows installer zip, the Windows portable zip, SHA256SUMS.txt
     and manifest.json. The builds are reproducible.
  2. Signs manifest.json with the GreyNOC release key: manifest.json.sig (Ed25519 over the manifest's exact
     bytes) and manifest-ssh.sig (the same key in OpenSSH's format, namespace gnoc-code-release, for people to
     check by hand with ssh-keygen). The manifest names every package's size and SHA-256, so the one signature
     covers the release.
  3. Verifies what it just wrote, the way the download page and a careful person would.
  4. --site: swaps the folder the website serves gnoc code from (GNOC_CODE_SITE_DIR, default
     ~/Desktop/chat.grey-noc.com/public/downloads/gnoc-code) for the new release, whole, with two renames. The
     release it replaces is kept beside it as gnoc-code.previous. The website checks the signature and every
     hash itself before it offers anything, so a folder this did not write is never served.
  5. --github: creates the GitHub release (or adds to it) with the gh command.

Post-quantum. Once the release's ML-DSA-65 public key is pinned (gnoccode/mldsa.py RELEASE_PQ_KEY), step 2 also
writes manifest-mldsa.sig, a FIPS 204 signature over the same bytes under the context "gnoc-code-release", and
`verify` refuses a folder without a good one. Its key is derived from the same seed, so nothing else is needed.

The key is the one that signs gnoc chat (~/.config/gnoc-release/signing.key, or GNOC_SIGNING_KEY), in the same
passphrase-locked file. The passphrase is asked for at a terminal and nowhere else: there is deliberately no
environment variable or file that supplies it, so nothing unattended can sign a release. A release whose
version is not newer than the one being served is refused.
"""
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from gnoccode import ed25519, mldsa  # noqa: E402

# GNOC_CODE_DIST moves the folder (build.py reads the same variable). A TEST run must move it: with a test key
# and the real dist/, the suite re-signed the shipped release with a throwaway key and left it unverifiable.
DIST = os.environ.get("GNOC_CODE_DIST") or os.path.join(ROOT, "dist")
_REPO_DIST = os.path.realpath(os.path.join(ROOT, "dist"))
if os.environ.get("GNOC_CODE_TESTING") == "1" and os.path.realpath(DIST) == _REPO_DIST:
    sys.exit("refusing to run a test release into the repository's dist/: set GNOC_CODE_DIST to a scratch folder")
RELEASE_KEY = "8a983eb6c416a99d923943f04ca20195c95c3c2d99cd895c00e838dfdf2ce0b9"
SIGNING_KEY = os.path.expanduser(os.environ.get("GNOC_SIGNING_KEY", "~/.config/gnoc-release/signing.key"))
SITE_DIR = os.path.expanduser(os.environ.get(
    "GNOC_CODE_SITE_DIR", "~/Desktop/chat.grey-noc.com/public/downloads/gnoc-code"))
SSHSIG_NAMESPACE = b"gnoc-code-release"
SSH_SIGNER_ID = "gnoc-release"
KEY_MAGIC = "gnoc-key-v1"
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
KINDS = ("linux", "deb", "windows", "windows-portable", "windows-setup")
SIGNED = ("manifest.json", "manifest.json.sig", "manifest-ssh.sig", "SHA256SUMS.txt")
NOTES_MAX = 600
REPO = "GreyNOC/gnoc-code"


def release_key():
    """The public half releases are checked against. The test suite signs with a key of its own."""
    if os.environ.get("GNOC_CODE_TESTING") == "1" and re.fullmatch(r"[0-9a-f]{64}", os.environ.get(
            "GNOC_CODE_TEST_RELEASE_KEY", "")):
        return os.environ["GNOC_CODE_TEST_RELEASE_KEY"]
    return RELEASE_KEY


# --------------------------------------------------------------------------- the key
def _read_key_file():
    """('plain', seed) or ('enc', fields), in the format gnoc chat's release tooling writes (gnoc-key-v1)."""
    try:
        with open(SIGNING_KEY, encoding="ascii") as fh:
            lines = [ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    except (OSError, UnicodeDecodeError):
        sys.exit(f"no release signing key at {SIGNING_KEY} (set GNOC_SIGNING_KEY); nothing was signed.")
    if os.stat(SIGNING_KEY).st_mode & 0o077:
        sys.exit(f"{SIGNING_KEY} is readable by other users; chmod 600 it first")
    if lines and lines[0] == KEY_MAGIC:
        try:
            params = dict(kv.split("=") for kv in lines[1].split()[1:])
            fields = {"n": int(params["n"]), "r": int(params["r"]), "p": int(params["p"])}
            for ln in lines[2:5]:
                name, value = ln.split()
                fields[name] = bytes.fromhex(value)
            if not (len(fields["salt"]) == 16 and len(fields["seed"]) == 32 and len(fields["mac"]) == 32):
                raise ValueError
        except (IndexError, KeyError, ValueError):
            sys.exit(f"{SIGNING_KEY} is an encrypted key file, but it is damaged")
        return "enc", fields
    try:
        seed = bytes.fromhex(lines[0])
    except (ValueError, IndexError):
        sys.exit(f"{SIGNING_KEY} is not an Ed25519 seed or an encrypted gnoc key file")
    if len(seed) != 32:
        sys.exit(f"{SIGNING_KEY} is not an Ed25519 seed (32 bytes of hex)")
    return "plain", seed


def _unlock(fields, passphrase):
    dk = hashlib.scrypt(passphrase.encode("utf-8"), salt=fields["salt"], n=fields["n"], r=fields["r"], p=fields["p"],
                        maxmem=512 * 1024 * 1024, dklen=64)
    want = hmac.new(dk[32:], KEY_MAGIC.encode() + fields["salt"] + fields["seed"], hashlib.sha256).digest()
    if not hmac.compare_digest(want, fields["mac"]):
        return None
    return bytes(a ^ b for a, b in zip(fields["seed"], dk[:32], strict=True))


def signing_seed():
    kind, value = _read_key_file()
    if kind == "plain":
        seed = value
        if os.environ.get("GNOC_CODE_TESTING") != "1":
            print(f"WARNING: {SIGNING_KEY} is NOT encrypted. Anything that runs as this user can sign a release "
                  "with it.", file=sys.stderr)
    else:
        if not sys.stdin.isatty():
            sys.exit("the release key's passphrase is asked for at a terminal, and this is not one: nothing was "
                     "signed.\n  Run the command yourself in a terminal (an agent or a script cannot sign a "
                     "release, on purpose).")
        seed = None
        for _ in range(3):
            seed = _unlock(value, getpass.getpass("Release key passphrase: "))
            if seed:
                break
            print("  that passphrase does not unlock the key", file=sys.stderr)
        if not seed:
            sys.exit("the release key stayed locked; nothing was signed")
    if ed25519.public_key(seed).hex() != release_key():
        sys.exit(f"{SIGNING_KEY} is not the release key (its public half is not the pinned one); nothing was signed")
    pq = mldsa.pinned_key()
    if pq and mldsa.public_key(mldsa.seed_from(seed)) != pq:
        sys.exit("the pinned post-quantum key (gnoccode/mldsa.py) is not this release key's; nothing was signed")
    return seed


# --------------------------------------------------------------------------- signatures
def _ssh_str(b):
    return len(b).to_bytes(4, "big") + b


def _ssh_wire_pub(pub):
    return _ssh_str(b"ssh-ed25519") + _ssh_str(pub)


def signer_line():
    return f"{SSH_SIGNER_ID} ssh-ed25519 " + base64.b64encode(_ssh_wire_pub(bytes.fromhex(release_key()))).decode()


def sshsig(seed, message):
    """An OpenSSH signature (PROTOCOL.sshsig) over `message`: what `ssh-keygen -Y verify` checks."""
    pub = ed25519.public_key(seed)
    blob = (b"SSHSIG" + _ssh_str(SSHSIG_NAMESPACE) + _ssh_str(b"") + _ssh_str(b"sha512")
            + _ssh_str(hashlib.sha512(message).digest()))
    sig = ed25519.sign(seed, blob)
    body = (b"SSHSIG" + (1).to_bytes(4, "big") + _ssh_str(_ssh_wire_pub(pub)) + _ssh_str(SSHSIG_NAMESPACE)
            + _ssh_str(b"") + _ssh_str(b"sha512") + _ssh_str(_ssh_str(b"ssh-ed25519") + _ssh_str(sig)))
    b64 = base64.b64encode(body).decode()
    return ("-----BEGIN SSH SIGNATURE-----\n" + "\n".join(b64[i:i + 70] for i in range(0, len(b64), 70))
            + "\n-----END SSH SIGNATURE-----\n")


def _ssh_verify(folder):
    """`ssh-keygen -Y verify`, as the download page tells people to run it. None when ssh-keygen is not here."""
    exe = shutil.which("ssh-keygen")
    if not exe:
        return None
    with tempfile.NamedTemporaryFile("w", suffix=".signers", delete=False) as signers:
        signers.write(signer_line() + "\n")
    try:
        with open(os.path.join(folder, "manifest.json"), "rb") as fh:
            done = subprocess.run([exe, "-Y", "verify", "-f", signers.name, "-I", SSH_SIGNER_ID, "-n",
                                   SSHSIG_NAMESPACE.decode(), "-s", os.path.join(folder, "manifest-ssh.sig")],
                                  stdin=fh, capture_output=True)
        return done.returncode == 0
    finally:
        os.unlink(signers.name)


def read_manifest(folder):
    with open(os.path.join(folder, "manifest.json"), "rb") as fh:
        raw = fh.read()
    return raw, json.loads(raw.decode("utf-8"))


def verify(folder):
    """Every reason `folder` is not a good signed gnoc code release (an empty list: it is one)."""
    bad = []
    try:
        raw, m = read_manifest(folder)
        with open(os.path.join(folder, "manifest.json.sig"), encoding="ascii") as fh:
            sig = base64.b64decode(fh.read().strip(), validate=True)
    except (OSError, ValueError) as e:
        return [f"manifest or signature unreadable: {e}"]
    if not ed25519.verify(bytes.fromhex(release_key()), raw, sig):
        bad.append("manifest.json.sig does not verify against the release key")
    pq = mldsa.pinned_key()
    if pq:   # with the post-quantum key pinned, a release is one both keys signed
        try:
            with open(os.path.join(folder, mldsa.SIG_FILE), encoding="ascii") as fh:
                pq_sig = base64.b64decode(fh.read().strip(), validate=True)
        except (OSError, ValueError):
            pq_sig = b""
        if not mldsa.verify(pq, raw, pq_sig, mldsa.CONTEXT_GNOC_CODE):
            bad.append(f"{mldsa.SIG_FILE} is missing or does not verify against the pinned post-quantum key")
    if not isinstance(m, dict) or m.get("name") != "gnoc-code" or not VERSION_RE.match(str(m.get("version", ""))):
        return bad + ["the manifest is not a gnoc code release"]
    files = m.get("files") if isinstance(m.get("files"), dict) else {}
    if not files:
        bad.append("the manifest lists no files")
    for kind, meta in files.items():
        if kind not in KINDS:
            bad.append(f"the manifest lists a package kind the download page does not offer ({kind})")
            continue
        name = str(meta.get("file") or "")
        if os.path.basename(name) != name or m["version"] not in name:
            bad.append(f"{name!r} is not a package name for this version")
            continue
        try:
            with open(os.path.join(folder, name), "rb") as fh:
                blob = fh.read()
        except OSError:
            bad.append(f"{name} is missing")
            continue
        if len(blob) != meta.get("bytes") or hashlib.sha256(blob).hexdigest() != meta.get("sha256"):
            bad.append(f"{name} does not match its size or hash in the manifest")
    ssh = _ssh_verify(folder) if os.path.exists(os.path.join(folder, "manifest-ssh.sig")) else False
    if ssh is False:
        bad.append("manifest-ssh.sig is missing or does not verify with ssh-keygen")
    return bad


# --------------------------------------------------------------------------- steps
def build(notes):
    subprocess.run([sys.executable, os.path.join(ROOT, "build.py")], check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    raw, m = read_manifest(DIST)
    if notes:
        m["notes"] = notes
    with open(os.path.join(DIST, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(m, fh, indent=1, sort_keys=True)
        fh.write("\n")
    return m


def sign(folder):
    seed = signing_seed()
    with open(os.path.join(folder, "manifest.json"), "rb") as fh:
        raw = fh.read()
    with open(os.path.join(folder, "manifest.json.sig"), "w", encoding="ascii") as fh:
        fh.write(base64.b64encode(ed25519.sign(seed, raw)).decode() + "\n")
    with open(os.path.join(folder, "manifest-ssh.sig"), "w", encoding="ascii") as fh:
        fh.write(sshsig(seed, raw))
    pq_path = os.path.join(folder, mldsa.SIG_FILE)
    if mldsa.pinned_key():
        with open(pq_path, "w", encoding="ascii") as fh:
            fh.write(base64.b64encode(mldsa.sign(mldsa.seed_from(seed), raw, mldsa.CONTEXT_GNOC_CODE)).decode() + "\n")
    elif os.path.exists(pq_path):
        os.unlink(pq_path)   # never leave an older run's signature beside a manifest it does not sign


def signed_names(folder):
    """The signed files a release folder holds: the four every release has, and the post-quantum signature
    when this release carries one."""
    return list(SIGNED) + ([mldsa.SIG_FILE] if os.path.exists(os.path.join(folder, mldsa.SIG_FILE)) else [])


def _vtuple(v):
    return tuple(int(x) for x in v.split("."))


def served_version(site):
    """The version the website is serving from `site`, when that folder holds a release this key signed."""
    try:
        raw, m = read_manifest(site)
        with open(os.path.join(site, "manifest.json.sig"), encoding="ascii") as fh:
            sig = base64.b64decode(fh.read().strip(), validate=True)
    except (OSError, ValueError):
        return None
    if not ed25519.verify(bytes.fromhex(release_key()), raw, sig):
        return None      # a folder nobody signed is not a version to be newer than
    v = str(m.get("version", "")) if isinstance(m, dict) else ""
    return v if VERSION_RE.match(v) else None


def publish_site(manifest, site):
    version = manifest["version"]
    current = served_version(site)
    if current and _vtuple(version) <= _vtuple(current):
        sys.exit(f"{version} is already published." if version == current else
                 f"{version} is older than the published {current}. Nothing was published: raise VERSION "
                 "(and add a CHANGELOG entry) for a new release.")
    parent = os.path.dirname(site.rstrip("/"))
    if not os.path.isdir(parent):
        sys.exit(f"{parent} is not there. Set GNOC_CODE_SITE_DIR to the website's public/downloads/gnoc-code "
                 "folder; nothing was published.")
    names = [meta["file"] for meta in manifest["files"].values()] + signed_names(DIST)
    stage = tempfile.mkdtemp(prefix=".gnoc-code-stage-", dir=parent)
    try:
        for name in names:
            shutil.copy2(os.path.join(DIST, name), os.path.join(stage, name))
            os.chmod(os.path.join(stage, name), 0o644)
        os.chmod(stage, 0o755)  # noqa: S103 - the web server reads this folder; it holds only public downloads
        bad = verify(stage)
        if bad:
            sys.exit("the staged copy does not verify, so nothing was published: " + "; ".join(bad))
        previous = site.rstrip("/") + ".previous"
        shutil.rmtree(previous, ignore_errors=True)
        if os.path.isdir(site):
            os.rename(site, previous)
        os.rename(stage, site)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    print(f"published gnoc code {version} to {site}" + (f" (replacing {current})" if current else ""))
    print("  the download page shows it at once: /gnoc-code")


def publish_github(manifest):
    gh = shutil.which("gh")
    if not gh:
        sys.exit("the gh command is not installed, so nothing was uploaded to GitHub")
    tag = f"v{manifest['version']}"
    assets = [os.path.join(DIST, meta["file"]) for meta in manifest["files"].values()]
    assets += [os.path.join(DIST, n) for n in signed_names(DIST)]
    exists = subprocess.run([gh, "release", "view", tag, "-R", REPO], capture_output=True).returncode == 0
    if exists:
        subprocess.run([gh, "release", "upload", tag, "-R", REPO, "--clobber", *assets], check=True)
    else:
        notes = manifest.get("notes") or f"gnoc code {manifest['version']}. See CHANGELOG.md."
        subprocess.run([gh, "release", "create", tag, "-R", REPO, "--title", f"gnoc code {manifest['version']}",
                        "--notes", notes, *assets], check=True)
    print(f"uploaded {len(assets)} files to the GitHub release {tag}")


def main(argv):
    if argv and argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if argv and argv[0] == "verify":
        folder = argv[1] if len(argv) > 1 else DIST
        bad = verify(folder)
        print("\n".join(bad) if bad else f"{folder}: signatures and hashes check out")
        return 1 if bad else 0
    notes = os.environ.get("GNOC_CODE_RELEASE_NOTES", "")
    if "--notes" in argv:
        i = argv.index("--notes")
        notes = argv[i + 1] if i + 1 < len(argv) else ""
    notes = " ".join(notes.split())
    if len(notes) > NOTES_MAX:
        sys.exit(f"--notes is at most {NOTES_MAX} characters (one line about what changed)")
    unknown = [a for i, a in enumerate(argv) if a.startswith("-") and a not in ("--site", "--github", "--notes")]
    if unknown:
        sys.exit(f"unknown option {unknown[0]} (see  python3 release.py --help)")
    site = SITE_DIR if "--site" in argv else None
    manifest = build(notes)
    if not VERSION_RE.match(manifest["version"]):
        sys.exit(f"VERSION {manifest['version']!r} is not a release version (1.2.3)")
    if site:
        current = served_version(site)       # asked before the passphrase: no point signing what cannot go out
        if current and _vtuple(manifest["version"]) <= _vtuple(current):
            sys.exit(f"gnoc code {current} is already published and VERSION says {manifest['version']}. "
                     "Raise VERSION (and add a CHANGELOG entry) first; nothing was signed.")
    print(f"built gnoc code {manifest['version']}:")
    for meta in manifest["files"].values():
        print(f"  {meta['file']:<46} {meta['bytes'] / 1024:8.0f} KB  {meta['sha256'][:16]}")
    sign(DIST)
    bad = verify(DIST)
    if bad:
        sys.exit("the signed release does not verify: " + "; ".join(bad))
    print(f"signed and verified ({DIST})")
    if site:
        publish_site(manifest, site)
    if "--github" in argv:
        publish_github(manifest)
    if not site and "--github" not in argv:
        print("not published: add --site for the download page, --github for the GitHub release")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
