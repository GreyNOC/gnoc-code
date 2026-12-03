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
# release tooling. Empty until that key is pinned: nothing then asks for or writes the second signature.
RELEASE_PQ_KEY = ""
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
    if os.environ.get("GNOC_CODE_TESTING") == "1" and os.environ.get("GNOC_CODE_TEST_RELEASE_PQ_KEY"):
        text = os.environ["GNOC_CODE_TEST_RELEASE_PQ_KEY"]
    try:
        key = bytes.fromhex(text)
    except ValueError:
        return None
    return key if len(key) == PUB_LEN else None
