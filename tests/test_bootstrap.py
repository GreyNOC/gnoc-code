"""First-run install of gnoc chat: the signature, the hash and the unpacking each refuse what they should."""
import base64
import hashlib
import http.server
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gnoccode import bootstrap, ed25519  # noqa: E402

SEED = hashlib.sha256(b"gnoc-code test key, never real").digest()
PUB = ed25519.public_key(SEED)


class RFC8032(unittest.TestCase):
    VECTORS = [  # RFC 8032 section 7.1, tests 1-3: secret, public, message, signature
        ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
         "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
         "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
        ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
         "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
         "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
        ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
         "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
         "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
    ]

    def test_vectors(self):
        for sk, pk, msg, sig in self.VECTORS:
            sk, pk, msg, sig = (bytes.fromhex(x) for x in (sk, pk, msg, sig))
            self.assertEqual(ed25519.public_key(sk), pk)
            self.assertEqual(ed25519.sign(sk, msg), sig)
            self.assertTrue(ed25519.verify(pk, msg, sig))
            self.assertFalse(ed25519.verify(pk, msg + b"x", sig))
            bad = bytearray(sig)
            bad[5] ^= 1
            self.assertFalse(ed25519.verify(pk, msg, bytes(bad)))

    def test_s_not_below_l_is_refused(self):
        sk, pk, msg, sig = (bytes.fromhex(x) for x in self.VECTORS[0])
        s = int.from_bytes(sig[32:], "little") + ed25519._L
        self.assertFalse(ed25519.verify(pk, msg, sig[:32] + s.to_bytes(32, "little")))

    def test_wrong_lengths(self):
        self.assertFalse(ed25519.verify(b"x" * 31, b"", b"y" * 64))
        self.assertFalse(ed25519.verify(PUB, b"", b"y" * 63))


def make_release(root, version="2026.11.28.1", extra_members=(), drop_install=False, sign=True, name="gnoc-chat",
                 manifest_edit=None, package_edit=None):
    prefix = f"gnoc-chat-{version}"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        files = {f"{prefix}/gnoc-launcher": b"#!/bin/sh\n", f"{prefix}/VERSION": version.encode()}
        if not drop_install:
            files[f"{prefix}/install.sh"] = b"#!/bin/sh\nexit 0\n"
        for n, data in files.items():
            ti = tarfile.TarInfo(n)
            ti.size, ti.mode = len(data), 0o755
            tf.addfile(ti, io.BytesIO(data))
        for ti in extra_members:
            tf.addfile(ti, io.BytesIO(b""))
    blob = buf.getvalue()
    pkg = f"{prefix}-linux.tar.gz"
    meta = {"file": pkg, "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
    if package_edit:
        blob = package_edit(blob)
    with open(os.path.join(root, pkg), "wb") as fh:
        fh.write(blob)
    m = {"name": name, "version": version, "files": {"linux": meta}}
    if manifest_edit:
        manifest_edit(m)
    raw = json.dumps(m).encode()
    with open(os.path.join(root, "manifest.json"), "wb") as fh:
        fh.write(raw)
    sig = ed25519.sign(SEED, raw if sign else raw + b"tampered")
    with open(os.path.join(root, "manifest.json.sig"), "w") as fh:
        fh.write(base64.b64encode(sig).decode() + "\n")
    return m


class SignedRelease(unittest.TestCase):
    def setUp(self):
        self.www = tempfile.mkdtemp()
        handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=self.www, **k)  # noqa: E731
        http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.env = {"GNOC_CODE_TESTING": "1", "GNOC_CODE_TEST_RELEASE_KEY": PUB.hex(),
                    "GNOC_CODE_TEST_DOWNLOADS": f"http://127.0.0.1:{self.httpd.server_address[1]}/"}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.work = tempfile.mkdtemp()

    def tearDown(self):
        self.httpd.shutdown()
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.www, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def test_a_good_release_downloads_and_unpacks(self):
        make_release(self.www)
        m = bootstrap.signed_manifest()
        pkg = bootstrap.download(m["files"]["linux"], self.work)
        app = bootstrap.unpack(pkg, m["version"], os.path.join(self.work, "releases"))
        self.assertTrue(os.path.isfile(os.path.join(app, "install.sh")))

    def test_a_bad_signature_is_refused(self):
        make_release(self.www, sign=False)
        with self.assertRaisesRegex(bootstrap.SetupError, "not signed"):
            bootstrap.signed_manifest()

    def test_the_real_key_ignores_the_test_switch_when_testing_is_off(self):
        make_release(self.www)
        os.environ["GNOC_CODE_TESTING"] = "0"
        self.assertEqual(bootstrap._release_key().hex(), bootstrap.RELEASE_KEY)

    def test_a_signed_manifest_for_something_else_is_refused(self):
        make_release(self.www, name="something-else")
        with self.assertRaisesRegex(bootstrap.SetupError, "not a gnoc chat release"):
            bootstrap.signed_manifest()

    def test_a_package_that_does_not_match_is_refused_and_deleted(self):
        make_release(self.www, package_edit=lambda b: b[:-1] + bytes([b[-1] ^ 1]))
        m = bootstrap.signed_manifest()
        with self.assertRaisesRegex(bootstrap.SetupError, "does not match"):
            bootstrap.download(m["files"]["linux"], self.work)
        self.assertEqual(os.listdir(self.work), [])

    def test_unsafe_names_and_sizes_are_refused(self):
        for edit in (lambda m: m["files"]["linux"].update(file="../x.tar.gz"),
                     lambda m: m["files"]["linux"].update(bytes=-1),
                     lambda m: m["files"]["linux"].update(sha256="nothex")):
            make_release(self.www, manifest_edit=edit)
            m = bootstrap.signed_manifest()
            with self.assertRaises(bootstrap.SetupError):
                bootstrap.download(m["files"]["linux"], self.work)

    def _unpack_refuses(self, member):
        make_release(self.www, extra_members=[member])
        m = bootstrap.signed_manifest()
        pkg = bootstrap.download(m["files"]["linux"], self.work)
        with self.assertRaises(bootstrap.SetupError):
            bootstrap.unpack(pkg, m["version"], os.path.join(self.work, "releases"))
        self.assertFalse(os.path.exists(os.path.join(self.work, "releases", f"gnoc-chat-{m['version']}")))

    def test_unpack_refuses_links_escapes_and_absolute_paths(self):
        link = tarfile.TarInfo("gnoc-chat-2026.11.28.1/evil")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        self._unpack_refuses(link)
        self._unpack_refuses(tarfile.TarInfo("gnoc-chat-2026.11.28.1/../../escape"))
        self._unpack_refuses(tarfile.TarInfo("/abs"))
        self._unpack_refuses(tarfile.TarInfo("other-top/file"))

    def test_a_release_without_an_installer_is_refused(self):
        make_release(self.www, drop_install=True)
        m = bootstrap.signed_manifest()
        pkg = bootstrap.download(m["files"]["linux"], self.work)
        with self.assertRaisesRegex(bootstrap.SetupError, "install.sh"):
            bootstrap.unpack(pkg, m["version"], os.path.join(self.work, "releases"))

    def test_nobody_to_ask_means_no(self):
        self.assertFalse(bootstrap.ask("Install?") if not bootstrap.interactive() else False)


if __name__ == "__main__":
    unittest.main()
