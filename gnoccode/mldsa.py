"""ML-DSA-65 (FIPS 204), the post-quantum signature GreyNOC releases also carry (manifest-mldsa.sig).

Ed25519 falls to a large quantum computer and this does not, so once the release's ML-DSA public key is pinned
below, a release is taken only when BOTH signatures check: forging one needs both algorithms broken. In plain
Python for the same reason ed25519.py is: the standard library has neither, and the first run must not depend on
a package it has not installed yet. This is the standard's "pure" message form (a context string, no pre-hash).
It is the same code gnoc chat's updater carries, held there and here to two other implementations (noble's
@noble/post-quantum and OpenSSL 3.5), byte for byte, in both directions. sign() is for release.py, which runs it
on the maintainer's own machine; it is not constant-time.
"""
import hashlib
import hmac
import os

# The public half of the release's ML-DSA-65 key (1952 bytes as hex), from `gnoc_release.py key-pq` in gnoc chat's
# release tooling (pinned 2026-12-03). Were it empty, nothing would ask for or write the second signature.
RELEASE_PQ_KEY = (
    "4770a1443c134262277b298db2bbe711946f19d71ab0d7dfce47c95c231761cf34fae3e0cc4404e7b3f6aaf31365467b6804"
    "e04544d9998ebe3bc8a2eeea6e367dc46488578eb5b8dc6b7a5763cb9866d2eaf742230c558af8c09cd63030eec2660db289"
    "d010135ee076b773d1f0060629703459c74a655ea159928b8f2df54c1582db5670ce563e13127c6b6c2230aa95c3507eb445"
    "0556b29d469d567215260cd6b3a5f02f21ac6d6157d7779a01bcf363fca8ac3de1eb897fb253e3a5be7914cdc4751791e90d"
    "f1721bc76fe1b335d2b09bc749a1f8cfcabe4d354cfe148d6cfdd12f902fd2df34b83dd34f06736fcd35594cf7c3d32bf5b3"
    "c67a44443b23605a090c4c6ef120d0b0b9700e4589dbde031975b1d16a284d5960995ffc7a569bfd7e8ea2511459e6b457e5"
    "7655e5c0f9ddbaf22ac5b091552fc7332b366016e9e573efa72483d8a5475b5e27690c0462003cf55f2a1fbba2f6e096b9ac"
    "c4d1316d3ca6c899e290f04e053e2bd729d2df5b2ff7965f2d1df092c8a720a2dd3983ad91c8888fe0a19cb6551914c8ed20"
    "8126c1beb5067509130417a7178d4d9cc725ecf37d68fd63fffc206373bfa85a1363c793de18a2b2e4916fc652bce5f53170"
    "eefb5dbdd8e50adfa89253f7381084b79a2536783231116672a702b879ace318d8f0bd94b2754911720af3fa6341c7d9b6cb"
    "a6022fe3ff6a3b7e6b26b15a9a8c81c94d9812f7435116895c66c142b136fcd3db3a21aeaa748cb718b5242f8b2322c6ee2a"
    "d1438c9ec5511236f3fcaeb717fca2c3e90a439506a0910295974cecc2b9e12858b22936512467c8b430959e7fd343194737"
    "aa4e0dd5bacf9f5c286eb779f8003e2132472f055bcbb2320153862e6fdd451781b45778609a277c1587d2c577178b82b0c0"
    "01fb5697493c0095b4c72743a502caa2a780102d5ee4f51c85ff8793f394ba44b9eede5cef84c6947e7221e1b015eb6186b0"
    "29b62029106f0a74848cb49877cf9c8e4f4a30e2eafc096daddd7034f6fab2b4fd4b5e25e621d056ca75865cfa681e231c73"
    "c6c68f6305be4d411a0dc886b31e5a95b7e28e8e07d354c1a4b4a3cd1475f60bf5a9b84b20d5418fec20de359a7acb457b35"
    "4df72528421e456b5224579d60a26d42cf1c78512340bace159d18ac8a7846d3f74f21332917d133eccb39285ea8c775bb8b"
    "6556b39de6e54981bee1376f724d2304e35747efdba5e01a65e7e3854d0e4b0394014785abad25c43375638c4342a087e91e"
    "dd196936c217c51fffb13c3b72c8a7f6f8dd8dc903275af8c66b833cfcd8dbb54c789fafe78fae288199340f315d860fe296"
    "cde83c52a7043d44b20fa53d518dd016869afa9049dc3e54204dda9f20c8a2059e72c814920ae2c75156a727f8f01c2310bb"
    "f365850f1ad30201ee54a49a84f76fa443b5736ac8f9979809ee2e2a6855494652e3d124227bf995adffa17e76cf58dd41d1"
    "75e20b4da82aee4381b07fda667d9a342cddf741c08157b05820b6325ed7dae33b8abbea7032e9f5cb3f7d7d967404c1a5b7"
    "3af709c8d5baba0ff7e69605384c2d2a90b74a64a462c7da2d7770aa1d9946b370815aac30786cf39098e26238d734884f19"
    "59e14e8d32fe1841dadf1947c5ba7a942415c5d4c0dd37bc10e1ebf055e18951ad0c5e1b9872d56a67c6129247e987d8762f"
    "9727be3ed732e82db5d1a694cdbf509946d41bc6f1bf1c9ab6b065f973c388aa4d4091233001dbe687f9f67794ac5a086b83"
    "c3ac8493afd0a0e195b809f6c02e11bb997692b4f87f9e3d4dfbc944a6fdba97ef6ee0a67241a1d6a7ec6f54b625eb2e7f36"
    "e53574fcaf9cc91a10601aef7cf8bda62d48d54c240d9f4ca572118b40127427180222afed0579486c76d66a3df3d7515dab"
    "6e7434e76985f8fb93ba047cf737ee26b0e6033f6bd052bf8ea1967ac80ac539e3342de4c39e1058968a5fa98dcd10d2ff2d"
    "3f86cf754d1ed69a5094b3de244034024e9ef5b959d1869810bcf26ee3a32a5cf97ed5c64ba4c470efa0f082a86e67986536"
    "305c466b5cf508139bd4f3bc448642ef07e610f9a0e051b65fc3f9266034ced035baa8314b9e4c9ef406c0c7ffe1f6a58390"
    "b80801184eba8d5c869ca4fabf73754ad2a04f6f966c9882a1f79d867ff8ef58a0bddcb978aca0a47c2646ee897ceb97b7c9"
    "9e181f0421cee7ca4e9021105123c9dacf76bb95ce9059b8323a31df8d1f0372e2ae435211e806b54d58bbfaf9eedb66655e"
    "446f6e4c8e465a98950da09fb0b45aefd04423358e558305ed1061bba0fba0db600fd3606554fcc50d37ec71abfdbfa1fee3"
    "143dc244c6f35a4536c3a9a32712aa3ef0f95d38fec73d0551f76416a76d41dc83c17b86fe7b820ad1c436cf289b6acba00a"
    "b4336c3b32a5fd7cd72f50eb1b301e0a6ab6ff20ebe4e94b741da8c4a446d6c7367952d124fa3caeb33c535aed69da86570f"
    "2d6c23b1cadcb0967459439bedd9edca5284e244b8f9747868aba21aaae9b2a1b098d029c70a98029ff7a99bfa09e9a72120"
    "df5cd1d2c1146d30f038ec5a55bdce698ed4b10ac4fd72747eda8558361473f6991a983d706cdd570fdb741354a79e0125d5"
    "46cb5e1492eb1ad1cd3734b29532dde1bd617dba41ee57fdddb5741f4910248231013697935e534c3a21b2ee45843be6bf46"
    "eb846c0bdf7d4994ed3eb9d8b9148fa0c66cc4d43743a212e3b1a42db3c167325469ea5ffa1a670774faf59ee8aebc89dbc7"
    "e993"
)
SIG_FILE = "manifest-mldsa.sig"
# The ML-DSA context names the product, so a signature made for one never checks for the other.
CONTEXT_GNOC_CHAT = b"gnoc-chat-release"
CONTEXT_GNOC_CODE = b"gnoc-code-release"
SEED_LABEL = b"gnoc-release-mldsa65-v1\0"

_Q = 8380417
_MK, _ML, _MTAU, _MOMEGA = 6, 5, 49, 55
_MG1 = 1 << 19
_MG2 = (_Q - 1) // 32
_MBETA = _MTAU * 4
_MCT = 48
PUB_LEN = 32 + _MK * 320
SIG_LEN = _MCT + _ML * 640 + _MOMEGA + _MK
_ZETAS = [pow(1753, int(f"{i:08b}"[::-1], 2), _Q) for i in range(256)]


def _shake(data, n):
    return hashlib.shake_256(data).digest(n)


def _ntt(a):
    a = list(a)
    m, ln = 0, 128
    while ln >= 1:
        for start in range(0, 256, 2 * ln):
            m += 1
            z = _ZETAS[m]
            for j in range(start, start + ln):
                t = z * a[j + ln] % _Q
                a[j + ln] = (a[j] - t) % _Q
                a[j] = (a[j] + t) % _Q
        ln >>= 1
    return a


def _intt(a):
    a = list(a)
    m, ln = 256, 1
    while ln < 256:
        for start in range(0, 256, 2 * ln):
            m -= 1
            z = -_ZETAS[m]
            for j in range(start, start + ln):
                t = a[j]
                a[j] = (t + a[j + ln]) % _Q
                a[j + ln] = (t - a[j + ln]) * z % _Q
        ln <<= 1
    return [x * 8347681 % _Q for x in a]


def _pmul(a, b):
    return [x * y % _Q for x, y in zip(a, b, strict=True)]


def _dot(row, vec):
    """One row of the matrix times a vector, all in the NTT domain."""
    acc = [0] * 256
    for a, b in zip(row, vec, strict=True):
        acc = [(s + x * y) % _Q for s, x, y in zip(acc, a, b, strict=True)]
    return acc


def _centered(x):
    return x if x <= (_Q - 1) // 2 else x - _Q


def _norm(polys):
    return max(abs(_centered(x)) for p in polys for x in p)


def _pack(vals, bits):
    n = 0
    for i, v in enumerate(vals):
        n |= v << (i * bits)
    return n.to_bytes(len(vals) * bits // 8, "little")


def _unpack(b, bits):
    n = int.from_bytes(b, "little")
    mask = (1 << bits) - 1
    return [(n >> (i * bits)) & mask for i in range(len(b) * 8 // bits)]


def _rej_ntt(seed):
    """A uniform polynomial mod q from SHAKE128, three bytes a try (RejNTTPoly)."""
    n = 840
    while True:
        buf = hashlib.shake_128(seed).digest(n)
        out = []
        for i in range(0, n - 2, 3):
            z = buf[i] | buf[i + 1] << 8 | (buf[i + 2] & 0x7F) << 16
            if z < _Q:
                out.append(z)
                if len(out) == 256:
                    return out
        n *= 2


def _rej_eta(seed):
    """A polynomial with coefficients in [-4, 4] from SHAKE256, half a byte a try (RejBoundedPoly)."""
    n = 272
    while True:
        out = []
        for byte in _shake(seed, n):
            for half in (byte & 15, byte >> 4):
                if half < 9:
                    out.append((4 - half) % _Q)
                    if len(out) == 256:
                        return out
        n *= 2


def _matrix(rho):
    return [[_rej_ntt(rho + bytes([s, r])) for s in range(_ML)] for r in range(_MK)]


def _ball(seed):
    """The challenge: 49 coefficients of +1 or -1, the rest zero (SampleInBall)."""
    n = 264
    while True:
        buf = _shake(seed, n)
        signs = int.from_bytes(buf[:8], "little")
        c = [0] * 256
        pos, i = 8, 256 - _MTAU
        while i < 256 and pos < n:
            j = buf[pos]
            pos += 1
            if j > i:
                continue
            c[i] = c[j]
            c[j] = _Q - 1 if (signs >> (i + _MTAU - 256)) & 1 else 1
            i += 1
        if i == 256:
            return c
        n *= 2


def _decompose(r):
    r0 = r % (2 * _MG2)
    if r0 > _MG2:
        r0 -= 2 * _MG2
    if r - r0 == _Q - 1:
        return 0, r0 - 1
    return (r - r0) // (2 * _MG2), r0


def _keys(xi):
    """The whole key from its 32-byte seed: (public key bytes, what signing needs)."""
    if len(xi) != 32:
        raise ValueError("an ML-DSA seed is 32 bytes")
    h = _shake(xi + bytes([_MK, _ML]), 128)
    rho, rhop, key = h[:32], h[32:96], h[96:]
    mat = _matrix(rho)
    s1 = [_rej_eta(rhop + i.to_bytes(2, "little")) for i in range(_ML)]
    s2 = [_rej_eta(rhop + (i + _ML).to_bytes(2, "little")) for i in range(_MK)]
    s1h = [_ntt(p) for p in s1]
    t1, t0 = [], []
    for r in range(_MK):
        hi, lo = [], []
        for a, b in zip(_intt(_dot(mat[r], s1h)), s2[r], strict=True):
            x = (a + b) % _Q
            r0 = x & 8191
            if r0 > 4096:
                r0 -= 8192
            hi.append((x - r0) >> 13)
            lo.append(r0 % _Q)
        t1.append(hi)
        t0.append(lo)
    pub = rho + b"".join(_pack(p, 10) for p in t1)
    return pub, (key, _shake(pub, 64), mat, s1h, [_ntt(p) for p in s2], [_ntt(p) for p in t0])


def public_key(xi):
    return _keys(xi)[0]


def _mu(tr, msg, ctx):
    return _shake(tr + bytes([0, len(ctx)]) + ctx + msg, 64)


def sign(xi, msg, ctx=b"", rnd=None):
    """Sign `msg` under the key whose seed is `xi`. `rnd` is 32 fresh random bytes unless given
    (32 zero bytes make the signature the standard's deterministic one, which the tests compare)."""
    if len(ctx) > 255:
        raise ValueError("an ML-DSA context is at most 255 bytes")
    _, (key, tr, mat, s1h, s2h, t0h) = _keys(xi)
    mu = _mu(tr, msg, ctx)
    seed = _shake(key + (os.urandom(32) if rnd is None else rnd) + mu, 64)
    kappa = 0
    while True:
        y = [[(_MG1 - v) % _Q for v in _unpack(_shake(seed + (kappa + r).to_bytes(2, "little"), 640), 20)]
             for r in range(_ML)]
        kappa += _ML
        yh = [_ntt(p) for p in y]
        w = [_intt(_dot(mat[r], yh)) for r in range(_MK)]
        ct = _shake(mu + b"".join(_pack([_decompose(x)[0] for x in p], 4) for p in w), _MCT)
        ch = _ntt(_ball(ct))
        z = [[(a + b) % _Q for a, b in zip(y[i], _intt(_pmul(ch, s1h[i])), strict=True)] for i in range(_ML)]
        if _norm(z) >= _MG1 - _MBETA:
            continue
        r = [[(a - b) % _Q for a, b in zip(w[i], _intt(_pmul(ch, s2h[i])), strict=True)] for i in range(_MK)]
        if max(abs(_decompose(x)[1]) for p in r for x in p) >= _MG2 - _MBETA:
            continue
        ct0 = [_intt(_pmul(ch, t0h[i])) for i in range(_MK)]
        if _norm(ct0) >= _MG2:
            continue
        hints = [[j for j, (x, t) in enumerate(zip(r[i], ct0[i], strict=True))
                  if _decompose(x)[0] != _decompose((x + t) % _Q)[0]] for i in range(_MK)]
        if sum(len(h) for h in hints) > _MOMEGA:
            continue
        hb = bytearray(_MOMEGA + _MK)
        idx = 0
        for i, h in enumerate(hints):
            for j in h:
                hb[idx] = j
                idx += 1
            hb[_MOMEGA + i] = idx
        return ct + b"".join(_pack([_MG1 - _centered(x) for x in p], 20) for p in z) + bytes(hb)


def verify(pub, msg, sig, ctx=b""):
    if len(pub) != PUB_LEN or len(sig) != SIG_LEN or len(ctx) > 255:
        return False
    ct = sig[:_MCT]
    z = [[(_MG1 - v) % _Q for v in _unpack(sig[_MCT + 640 * i:_MCT + 640 * (i + 1)], 20)] for i in range(_ML)]
    hb = sig[_MCT + 640 * _ML:]
    hints = [[0] * 256 for _ in range(_MK)]
    idx = 0
    for i in range(_MK):   # the hint must be in its one canonical encoding, or the signature is refused
        end = hb[_MOMEGA + i]
        if end < idx or end > _MOMEGA:
            return False
        first = idx
        while idx < end:
            if idx > first and hb[idx - 1] >= hb[idx]:
                return False
            hints[i][hb[idx]] = 1
            idx += 1
    if any(hb[idx:_MOMEGA]):
        return False
    if _norm(z) >= _MG1 - _MBETA:
        return False
    mat = _matrix(pub[:32])
    mu = _mu(_shake(pub, 64), msg, ctx)
    ch = _ntt(_ball(ct))
    zh = [_ntt(p) for p in z]
    packed = []
    for r in range(_MK):
        t1h = _ntt([(x << 13) % _Q for x in _unpack(pub[32 + 320 * r:32 + 320 * (r + 1)], 10)])
        w = _intt([(a - c * t) % _Q for a, c, t in zip(_dot(mat[r], zh), ch, t1h, strict=True)])
        w1 = []
        for hint, x in zip(hints[r], w, strict=True):
            r1, r0 = _decompose(x)
            if hint:
                r1 = (r1 + 1) % 16 if r0 > 0 else (r1 - 1) % 16
            w1.append(r1)
        packed.append(_pack(w1, 4))
    return hmac.compare_digest(ct, _shake(mu + b"".join(packed), _MCT))


def seed_from(ed25519_seed):
    """The ML-DSA seed, derived from the release key's Ed25519 seed under a label of its own: one key file, one
    passphrase, one backup. Breaking Ed25519 recovers a scalar, never the seed, so it does not hand this over."""
    return hashlib.sha512(SEED_LABEL + ed25519_seed).digest()[:32]


def pinned_key():
    """The pinned public key as bytes, or None while there is none. The test suite pins one of its own."""
    text = RELEASE_PQ_KEY
    if os.environ.get("GNOC_CODE_TESTING") == "1":
        if os.environ.get("GNOC_CODE_TEST_RELEASE_PQ_KEY"):
            text = os.environ["GNOC_CODE_TEST_RELEASE_PQ_KEY"]
        elif os.environ.get("GNOC_CODE_TEST_RELEASE_KEY"):
            # a suite that signs with an Ed25519 key of its own cannot sign with the real key's post-quantum
            # half, so with the Ed25519 key swapped and no post-quantum key named, none is checked
            text = ""
    try:
        key = bytes.fromhex(text)
    except ValueError:
        return None
    return key if len(key) == PUB_LEN else None
