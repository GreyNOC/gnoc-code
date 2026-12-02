"""release.py: build, sign, verify, publish to the download page's folder. Signed here with a key made for the
run (GNOC_CODE_TESTING + GNOC_CODE_TEST_RELEASE_KEY, the switch bootstrap.py's own tests use)."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from helpers import ROOT

sys.path.insert(0, ROOT)
from gnoccode import ed25519  # noqa: E402

VERSION = open(os.path.join(ROOT, "VERSION")).read().strip()


class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gnoc-code-release-")
        self.seed = os.urandom(32)
        self.key = os.path.join(self.tmp, "signing.key")
        with open(self.key, "w") as fh:
            fh.write(self.seed.hex() + "\n")
        os.chmod(self.key, 0o600)
        self.pub = ed25519.public_key(self.seed).hex()
        os.mkdir(os.path.join(self.tmp, "downloads"))
        self.site = os.path.join(self.tmp, "downloads", "gnoc-code")
        self.env = dict(os.environ, GNOC_CODE_TESTING="1", GNOC_CODE_TEST_RELEASE_KEY=self.pub, GNOC_SIGNING_KEY=self.key,
                        GNOC_CODE_SITE_DIR=self.site,
                        # never the repository's dist/: that is the signed release (release.py refuses it in a test)
                        GNOC_CODE_DIST=os.path.join(self.tmp, "dist"))
        self.env.pop("GNOC_CODE_RELEASE_NOTES", None)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_release(self, *args, env=None):
        return subprocess.run([sys.executable, os.path.join(ROOT, "release.py"), *args], env=env or self.env, cwd=ROOT,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)

    def test_one_command_builds_signs_and_publishes_a_release_that_verifies(self):
        r = self.run_release("--site", "--notes", "What   changed,\n in one line.")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        raw = open(os.path.join(self.site, "manifest.json"), "rb").read()
        m = json.loads(raw)
        self.assertEqual((m["name"], m["version"], m["notes"]), ("gnoc-code", VERSION, "What changed, in one line."))
        self.assertLessEqual({"linux", "deb", "windows", "windows-portable"}, set(m["files"]))
        self.assertLessEqual(set(m["files"]), {"linux", "deb", "windows", "windows-portable", "windows-setup"})
        sig = base64.b64decode(open(os.path.join(self.site, "manifest.json.sig")).read().strip())
        self.assertTrue(ed25519.verify(bytes.fromhex(self.pub), raw, sig))
        for meta in m["files"].values():
            blob = open(os.path.join(self.site, meta["file"]), "rb").read()
            self.assertEqual((len(blob), hashlib.sha256(blob).hexdigest()), (meta["bytes"], meta["sha256"]))
        self.assertEqual(sorted(os.listdir(self.site)),
                         sorted([f["file"] for f in m["files"].values()] + ["manifest.json", "manifest.json.sig",
                                                                             "manifest-ssh.sig", "SHA256SUMS.txt"]))
        self.assertEqual(os.stat(self.site).st_mode & 0o777, 0o755)
        self.assertEqual(self.run_release("verify", self.site).returncode, 0)
        if shutil.which("ssh-keygen"):
            # exactly what the download page tells a person to run, in gnoc code's own namespace and no other
            signers = os.path.join(self.tmp, "gnoc-release.signers")
            wire = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes.fromhex(self.pub)
            with open(signers, "w") as fh:
                fh.write("gnoc-release ssh-ed25519 " + base64.b64encode(wire).decode() + "\n")

            def check(namespace):
                return subprocess.run(["ssh-keygen", "-Y", "verify", "-f", signers, "-I", "gnoc-release", "-n", namespace,
                                       "-s", os.path.join(self.site, "manifest-ssh.sig")], input=raw,
                                      capture_output=True).returncode
            self.assertEqual(check("gnoc-code-release"), 0)
            self.assertNotEqual(check("gnoc-chat-release"), 0)

        # the same version again, or an older one, is refused before anything is signed, and the folder is untouched
        before = os.stat(os.path.join(self.site, "manifest.json")).st_mtime_ns
        again = self.run_release("--site")
        self.assertEqual(again.returncode, 1)
        self.assertIn("already published", again.stderr)
        self.assertEqual(os.stat(os.path.join(self.site, "manifest.json")).st_mtime_ns, before)

        # a package changed after signing: verify says which
        name = m["files"]["windows"]["file"]
        with open(os.path.join(self.site, name), "ab") as fh:
            fh.write(b"x")
        bad = self.run_release("verify", self.site)
        self.assertEqual(bad.returncode, 1)
        self.assertIn(name, bad.stdout)

    def test_a_folder_nobody_signed_is_replaced_not_obeyed(self):
        """A hand-written manifest claiming a huge version must not block a real release."""
        os.mkdir(self.site)
        with open(os.path.join(self.site, "manifest.json"), "w") as fh:
            json.dump({"name": "gnoc-code", "version": "999.0.0", "files": {}}, fh)
        with open(os.path.join(self.site, "manifest.json.sig"), "w") as fh:
            fh.write(base64.b64encode(b"\x00" * 64).decode() + "\n")
        r = self.run_release("--site")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.load(open(os.path.join(self.site, "manifest.json")))["version"], VERSION)
        self.assertTrue(os.path.isdir(self.site + ".previous"), "the replaced folder is kept, one generation")

    def test_nothing_unattended_can_sign(self):
        # a locked key needs a passphrase typed at a terminal, and there is none here
        locked = os.path.join(self.tmp, "locked.key")
        with open(locked, "w") as fh:
            fh.write("gnoc-key-v1\nscrypt n=16384 r=8 p=1\nsalt " + "00" * 16 + "\nseed " + "11" * 32 + "\nmac "
                     + "22" * 32 + "\n")
        os.chmod(locked, 0o600)
        r = self.run_release("--site", env=dict(self.env, GNOC_SIGNING_KEY=locked))
        self.assertEqual(r.returncode, 1)
        self.assertIn("asked for at a terminal", r.stderr)
        self.assertFalse(os.path.exists(self.site))
        # a key that is not the pinned release key signs nothing
        other = os.path.join(self.tmp, "other.key")
        with open(other, "w") as fh:
            fh.write(os.urandom(32).hex() + "\n")
        os.chmod(other, 0o600)
        r = self.run_release("--site", env=dict(self.env, GNOC_SIGNING_KEY=other))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not the release key", r.stderr)
        # a key file other users can read is refused, and so is no key at all
        os.chmod(self.key, 0o644)
        self.assertIn("readable by other users", self.run_release("--site").stderr)
        self.assertIn("no release signing key", self.run_release("--site", env=dict(self.env, GNOC_SIGNING_KEY="/nonexistent")).stderr)
        self.assertFalse(os.path.exists(self.site))
        # and the test switch does nothing without GNOC_CODE_TESTING: the real key is the only one trusted
        os.chmod(self.key, 0o600)
        r = self.run_release("--site", env=dict(self.env, GNOC_CODE_TESTING="0"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not the release key", r.stderr)

    def test_the_locked_key_format_is_the_one_gnoc_chats_tooling_writes(self):
        """scrypt + HMAC, seed XOR the first half of the derived key: unlocked with the passphrase, and only it."""
        import hmac
        sys.path.insert(0, ROOT)
        import release
        salt, n, r, p = os.urandom(16), 2 ** 14, 8, 1
        dk = hashlib.scrypt(b"correct horse battery", salt=salt, n=n, r=r, p=p, dklen=64)
        masked = bytes(a ^ b for a, b in zip(self.seed, dk[:32]))
        mac = hmac.new(dk[32:], b"gnoc-key-v1" + salt + masked, hashlib.sha256).digest()
        fields = {"n": n, "r": r, "p": p, "salt": salt, "seed": masked, "mac": mac}
        self.assertEqual(release._unlock(fields, "correct horse battery"), self.seed)
        self.assertIsNone(release._unlock(fields, "wrong"))


if __name__ == "__main__":
    unittest.main()
