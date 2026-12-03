"""The post-quantum co-signature (gnoccode/mldsa.py, FIPS 204 ML-DSA-65): the algorithm against a known answer
another implementation produced, the first run refusing a gnoc chat release that lacks it once the key is pinned,
and release.py writing and checking it for gnoc code's own releases."""
import base64
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from helpers import ROOT

sys.path.insert(0, ROOT)
from gnoccode import bootstrap, ed25519, mldsa  # noqa: E402
from test_bootstrap import PUB, SEED, make_release  # noqa: E402

# RFC 8032's first test seed, reused as an ML-DSA seed. The digests are of the key and of the deterministic
# signature noble's @noble/post-quantum makes over b"gnoc" in the gnoc chat context; gnoc chat's updater and the
# website's verifier pin the same two.
KAT_SEED = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
KAT_PUB = "6f0eeb592fcf46bbe03ff080ed9b7db54bc6c2aed9358323873a12bfda6c796a"
KAT_SIG = "1139a3cfa894e3363256663e3d94ab333b442a8c1cdf3bdf3cdb395c9cc1c73d"


class Algorithm(unittest.TestCase):
    def test_known_answer(self):
        pub = mldsa.public_key(KAT_SEED)
        self.assertEqual((len(pub), hashlib.sha256(pub).hexdigest()), (mldsa.PUB_LEN, KAT_PUB))
        sig = mldsa.sign(KAT_SEED, b"gnoc", mldsa.CONTEXT_GNOC_CHAT, rnd=bytes(32))
        self.assertEqual((len(sig), hashlib.sha256(sig).hexdigest()), (mldsa.SIG_LEN, KAT_SIG))
        self.assertTrue(mldsa.verify(pub, b"gnoc", sig, mldsa.CONTEXT_GNOC_CHAT))

    def test_anything_but_the_signed_bytes_key_and_product_is_refused(self):
        pub = mldsa.public_key(KAT_SEED)
        sig = mldsa.sign(KAT_SEED, b"manifest", mldsa.CONTEXT_GNOC_CODE)
        self.assertNotEqual(sig, mldsa.sign(KAT_SEED, b"manifest", mldsa.CONTEXT_GNOC_CODE), "signing is randomized")
        self.assertTrue(mldsa.verify(pub, b"manifest", sig, mldsa.CONTEXT_GNOC_CODE))
        self.assertFalse(mldsa.verify(pub, b"manifest ", sig, mldsa.CONTEXT_GNOC_CODE))
        self.assertFalse(mldsa.verify(pub, b"manifest", sig, mldsa.CONTEXT_GNOC_CHAT), "the other product's context")
        self.assertFalse(mldsa.verify(pub, b"manifest", sig))
        self.assertFalse(mldsa.verify(mldsa.public_key(bytes(32)), b"manifest", sig, mldsa.CONTEXT_GNOC_CODE))
        for at in (0, 47, 48, 2000, mldsa.SIG_LEN - 62, mldsa.SIG_LEN - 1):   # the challenge, z, the hint
            bad = bytearray(sig)
            bad[at] ^= 1
            self.assertFalse(mldsa.verify(pub, b"manifest", bytes(bad), mldsa.CONTEXT_GNOC_CODE), at)
        self.assertFalse(mldsa.verify(pub, b"manifest", sig[:-1], mldsa.CONTEXT_GNOC_CODE))
        self.assertFalse(mldsa.verify(pub[:-1], b"manifest", sig, mldsa.CONTEXT_GNOC_CODE))
        self.assertFalse(mldsa.verify(pub, b"manifest", b"", mldsa.CONTEXT_GNOC_CODE))

    def test_the_seed_is_derived_under_its_own_label(self):
        derived = mldsa.seed_from(KAT_SEED)
        self.assertEqual(derived, hashlib.sha512(b"gnoc-release-mldsa65-v1\0" + KAT_SEED).digest()[:32])
        self.assertNotEqual(derived, KAT_SEED)

    def test_the_pin_is_the_one_the_release_builder_wrote_when_that_file_is_here(self):
        built = os.path.expanduser("~/Desktop/BUG_BOUNTY/scripts/gnoc_release_pq.pub")
        if not os.path.isfile(built):
            self.skipTest("the release builder's pin is not on this machine")
        with open(built, encoding="ascii") as fh:
            want = "".join(ln.strip() for ln in fh if not ln.startswith("#"))
        self.assertEqual(mldsa.RELEASE_PQ_KEY, want)

    def test_the_pin_is_empty_or_a_key_and_only_a_test_run_can_swap_it(self):
        self.assertIn(len(mldsa.RELEASE_PQ_KEY), (0, 2 * mldsa.PUB_LEN))
        swapped = mldsa.public_key(bytes(32)).hex()
        names = ("GNOC_CODE_TESTING", "GNOC_CODE_TEST_RELEASE_PQ_KEY", "GNOC_CODE_TEST_RELEASE_KEY")
        old = {k: os.environ.get(k) for k in names}
        try:
            os.environ.update(GNOC_CODE_TESTING="0", GNOC_CODE_TEST_RELEASE_PQ_KEY=swapped, GNOC_CODE_TEST_RELEASE_KEY="00" * 32)
            self.assertEqual((mldsa.pinned_key() or b"").hex(), mldsa.RELEASE_PQ_KEY, "no switch, no swap")
            os.environ["GNOC_CODE_TESTING"] = "1"
            self.assertEqual(mldsa.pinned_key().hex(), swapped)
            os.environ["GNOC_CODE_TEST_RELEASE_PQ_KEY"] = "abcd"
            self.assertIsNone(mldsa.pinned_key())
            del os.environ["GNOC_CODE_TEST_RELEASE_PQ_KEY"]
            self.assertIsNone(mldsa.pinned_key(), "a swapped Ed25519 key with no post-quantum key named checks none")
            del os.environ["GNOC_CODE_TEST_RELEASE_KEY"]
            self.assertEqual((mldsa.pinned_key() or b"").hex(), mldsa.RELEASE_PQ_KEY)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class FirstRunWithBothKeys(unittest.TestCase):
    """bootstrap.signed_manifest() against a gnoc chat release, with the post-quantum key pinned."""

    def setUp(self):
        self.www = tempfile.mkdtemp()
        handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=self.www, **k)  # noqa: E731
        http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.pq_seed = mldsa.seed_from(SEED)
        self.env = {"GNOC_CODE_TESTING": "1", "GNOC_CODE_TEST_RELEASE_KEY": PUB.hex(),
                    "GNOC_CODE_TEST_RELEASE_PQ_KEY": mldsa.public_key(self.pq_seed).hex(),
                    "GNOC_CODE_TEST_DOWNLOADS": f"http://127.0.0.1:{self.httpd.server_address[1]}/"}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        self.httpd.shutdown()
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.www, ignore_errors=True)

    def cosign(self, seed=None, ctx=mldsa.CONTEXT_GNOC_CHAT, edit=lambda raw: raw):
        raw = open(os.path.join(self.www, "manifest.json"), "rb").read()
        with open(os.path.join(self.www, mldsa.SIG_FILE), "w") as fh:
            fh.write(base64.b64encode(mldsa.sign(seed or self.pq_seed, edit(raw), ctx)).decode() + "\n")

    def test_both_signatures_are_accepted(self):
        make_release(self.www)
        self.cosign()
        self.assertEqual(bootstrap.signed_manifest()["name"], "gnoc-chat")

    def test_the_ed25519_signature_alone_is_refused(self):
        make_release(self.www)
        with self.assertRaisesRegex(bootstrap.SetupError, "both GreyNOC release keys"):
            bootstrap.signed_manifest()
        for how in ({"seed": bytes(32)}, {"ctx": mldsa.CONTEXT_GNOC_CODE}, {"edit": lambda raw: raw + b" "}):
            self.cosign(**how)
            with self.assertRaisesRegex(bootstrap.SetupError, "both GreyNOC release keys"):
                bootstrap.signed_manifest()
        with open(os.path.join(self.www, mldsa.SIG_FILE), "w") as fh:
            fh.write("not base64!!\n")
        with self.assertRaisesRegex(bootstrap.SetupError, "both GreyNOC release keys"):
            bootstrap.signed_manifest()

    def test_the_ml_dsa_signature_alone_is_refused(self):
        make_release(self.www, sign=False)
        self.cosign()
        with self.assertRaisesRegex(bootstrap.SetupError, "not signed with the GreyNOC release key"):
            bootstrap.signed_manifest()

    def test_without_a_pinned_key_the_file_is_never_asked_for(self):
        make_release(self.www)
        os.environ.pop("GNOC_CODE_TEST_RELEASE_PQ_KEY")
        self.assertEqual(bootstrap.signed_manifest()["name"], "gnoc-chat")


class ReleaseWithBothKeys(unittest.TestCase):
    """release.py with the post-quantum key pinned: it writes, publishes and checks manifest-mldsa.sig."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gnoc-code-release-pq-")
        self.seed = os.urandom(32)
        self.key = os.path.join(self.tmp, "signing.key")
        with open(self.key, "w") as fh:
            fh.write(self.seed.hex() + "\n")
        os.chmod(self.key, 0o600)
        self.pq_pub = mldsa.public_key(mldsa.seed_from(self.seed))
        os.mkdir(os.path.join(self.tmp, "downloads"))
        self.site = os.path.join(self.tmp, "downloads", "gnoc-code")
        self.env = dict(os.environ, GNOC_CODE_TESTING="1", GNOC_CODE_TEST_RELEASE_KEY=ed25519.public_key(self.seed).hex(),
                        GNOC_CODE_TEST_RELEASE_PQ_KEY=self.pq_pub.hex(), GNOC_SIGNING_KEY=self.key,
                        GNOC_CODE_SITE_DIR=self.site, GNOC_CODE_DIST=os.path.join(self.tmp, "dist"))
        self.env.pop("GNOC_CODE_RELEASE_NOTES", None)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_release(self, *args, env=None):
        return subprocess.run([sys.executable, os.path.join(ROOT, "release.py"), *args], env=env or self.env, cwd=ROOT,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)

    def test_a_release_is_signed_published_and_verified_with_both_keys(self):
        r = self.run_release("--site")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        raw = open(os.path.join(self.site, "manifest.json"), "rb").read()
        self.assertEqual(json.loads(raw)["name"], "gnoc-code")
        sig = base64.b64decode(open(os.path.join(self.site, mldsa.SIG_FILE)).read().strip(), validate=True)
        self.assertTrue(mldsa.verify(self.pq_pub, raw, sig, mldsa.CONTEXT_GNOC_CODE))
        self.assertFalse(mldsa.verify(self.pq_pub, raw, sig, mldsa.CONTEXT_GNOC_CHAT), "never a gnoc chat signature")
        self.assertEqual(self.run_release("verify", self.site).returncode, 0)

        # the same folder without the file, or with another key's, is not a release
        os.rename(os.path.join(self.site, mldsa.SIG_FILE), os.path.join(self.tmp, "kept.sig"))
        r = self.run_release("verify", self.site)
        self.assertEqual(r.returncode, 1)
        self.assertIn(mldsa.SIG_FILE, r.stdout)
        with open(os.path.join(self.site, mldsa.SIG_FILE), "w") as fh:
            fh.write(base64.b64encode(mldsa.sign(bytes(32), raw, mldsa.CONTEXT_GNOC_CODE)).decode() + "\n")
        self.assertEqual(self.run_release("verify", self.site).returncode, 1)

        # with no pinned key the same folder verifies as it always did
        env = dict(self.env)
        env.pop("GNOC_CODE_TEST_RELEASE_PQ_KEY")
        self.assertEqual(self.run_release("verify", self.site, env=env).returncode, 0)

    def test_a_pin_that_is_not_this_keys_signs_nothing(self):
        env = dict(self.env, GNOC_CODE_TEST_RELEASE_PQ_KEY=mldsa.public_key(bytes(32)).hex())
        r = self.run_release(env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("post-quantum key", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "dist", "manifest.json.sig")))


if __name__ == "__main__":
    unittest.main()
