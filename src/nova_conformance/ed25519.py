"""Pure-Python Ed25519 (RFC 8032) signing/verification.

Fallback used when the ``cryptography`` package is unavailable (the
signing tool prefers ``cryptography`` and delegates here otherwise).
No third-party dependencies; point arithmetic uses extended twisted
Edwards coordinates so a signature takes milliseconds, not seconds.

Keys are raw bytes: a private key is the 32-byte seed, a public key is
the 32-byte encoded point, a signature is 64 bytes (R || S).
Verification is cofactorless (``[S]B == R + [H(R||A||M)]A``) with a
canonical-S check, matching RFC 8032 section 5.1.
"""
from __future__ import annotations

import hashlib

_q = 2**255 - 19
_l = 2**252 + 27742317777372353535851937790883648493
_d = (-121665 * pow(121666, _q - 2, _q)) % _q
_I = pow(2, (_q - 1) // 4, _q)  # sqrt(-1)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _clamp(h32: bytes) -> int:
    a = bytearray(h32)
    a[0] &= 248
    a[31] &= 63
    a[31] |= 64
    return int.from_bytes(a, "little")


# Extended coordinates (X, Y, Z, T): x = X/Z, y = Y/Z, T = XY/Z, a = -1.
def _from_xy(x: int, y: int):
    return (x % _q, y % _q, 1, (x * y) % _q)


def _recover_x(y: int, sign: int) -> int:
    """Recover x from y on -x^2 + y^2 = 1 + d x^2 y^2, choosing the
    root whose low bit equals ``sign``.  Raises ValueError off-curve."""
    xx = ((y * y - 1) * pow(_d * y * y + 1, _q - 2, _q)) % _q
    x = pow(xx, (_q + 3) // 8, _q)
    if (x * x - xx) % _q != 0:
        x = (x * _I) % _q
    if (x * x - xx) % _q != 0:
        raise ValueError("point is not on the curve")
    if (x & 1) != sign:
        x = _q - x
    return x


_By = (4 * pow(5, _q - 2, _q)) % _q
_Bx = _recover_x(_By, 0)
_B = _from_xy(_Bx, _By)
_IDENTITY = (0, 1, 1, 0)


def _add(P, Q):
    X1, Y1, Z1, T1 = P
    X2, Y2, Z2, T2 = Q
    A = ((Y1 - X1) * (Y2 - X2)) % _q
    B = ((Y1 + X1) * (Y2 + X2)) % _q
    C = (2 * _d * T1 * T2) % _q
    D = (2 * Z1 * Z2) % _q
    E = (B - A) % _q
    F = (D - C) % _q
    G = (D + C) % _q
    H = (B + A) % _q
    return ((E * F) % _q, (G * H) % _q, (F * G) % _q, (E * H) % _q)


def _mul(P, e: int):
    if e < 0:
        raise ValueError("negative scalar")
    Q = _IDENTITY
    while e:
        if e & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        e >>= 1
    return Q


def _encode(P) -> bytes:
    X, Y, Z, _T = P
    zinv = pow(Z, _q - 2, _q)
    x = (X * zinv) % _q
    y = (Y * zinv) % _q
    out = bytearray(y.to_bytes(32, "little"))
    if x & 1:
        out[31] |= 0x80
    return bytes(out)


def _decode(enc: bytes):
    if len(enc) != 32:
        raise ValueError("encoded point must be 32 bytes")
    sign = (enc[31] >> 7) & 1
    y = int.from_bytes(enc, "little") & ((1 << 255) - 1)
    if y >= _q:
        raise ValueError("non-canonical y coordinate")
    x = _recover_x(y, sign)
    return _from_xy(x, y)


def _check_seed(private_seed: bytes) -> bytes:
    if len(private_seed) != 32:
        raise ValueError("Ed25519 private seed must be 32 bytes")
    return bytes(private_seed)


def public_key(private_seed: bytes) -> bytes:
    """32-byte public key for a 32-byte private seed."""
    h = _sha512(_check_seed(private_seed))
    return _encode(_mul(_B, _clamp(h[:32])))


def sign(private_seed: bytes, message: bytes) -> bytes:
    """64-byte Ed25519 signature of ``message`` (RFC 8032, deterministic)."""
    h = _sha512(_check_seed(private_seed))
    a = _clamp(h[:32])
    prefix = h[32:]
    pub = _encode(_mul(_B, a))
    r = int.from_bytes(_sha512(prefix + message), "little") % _l
    R_enc = _encode(_mul(_B, r))
    k = int.from_bytes(_sha512(R_enc + pub + message), "little") % _l
    S = (r + k * a) % _l
    return R_enc + S.to_bytes(32, "little")


def verify(public_key_bytes: bytes, message: bytes, signature: bytes) -> bool:
    """True iff ``signature`` is a valid Ed25519 signature of ``message``.

    Malformed keys/signatures return False rather than raising."""
    try:
        if len(public_key_bytes) != 32 or len(signature) != 64:
            return False
        R_enc, S_bytes = signature[:32], signature[32:]
        S = int.from_bytes(S_bytes, "little")
        if S >= _l:
            return False
        A = _decode(public_key_bytes)
        R = _decode(R_enc)
        k = int.from_bytes(
            _sha512(R_enc + public_key_bytes + message), "little") % _l
        # [S]B == R + [k]A  (compare affine x,y via cross-multiplication)
        left = _mul(_B, S)
        right = _add(R, _mul(A, k))
        X1, Y1, Z1, _ = left
        X2, Y2, Z2, _ = right
        return (X1 * Z2 - X2 * Z1) % _q == 0 and (Y1 * Z2 - Y2 * Z1) % _q == 0
    except (ValueError, OverflowError):
        return False


# --------------------------------------------------------------------------
# Key-material parsing (shared by tools/sign_manifest.py and the CLI).
# Accepted encodings: raw bytes, hex text, or PEM (PEM needs the
# optional ``cryptography`` package).  A 64-byte raw private key is
# taken as seed || public key (seed = first half).

def _pem_to_raw(data: bytes, *, private: bool) -> bytes:
    try:
        from cryptography.hazmat.primitives import serialization
    except ImportError as e:
        raise ValueError(
            "PEM Ed25519 keys require the 'cryptography' package; "
            "use a raw 32-byte or hex key file instead") from e
    if private:
        key = serialization.load_pem_private_key(data, password=None)
        return key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption())
    try:
        key = serialization.load_pem_public_key(data)
    except ValueError:
        key = serialization.load_pem_private_key(data, password=None)
        return key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw)
    return key.public_bytes(serialization.Encoding.Raw,
                            serialization.PublicFormat.Raw)


def _hex_or_none(stripped: bytes, nbytes: int) -> bytes | None:
    if len(stripped) != 2 * nbytes:
        return None
    try:
        return bytes.fromhex(stripped.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return None


def parse_private_seed(data: bytes) -> bytes:
    """32-byte Ed25519 seed from raw / hex / PEM private key material."""
    stripped = data.strip()
    if stripped.startswith(b"-----BEGIN"):
        return _check_seed(_pem_to_raw(stripped, private=True))
    got = _hex_or_none(stripped, 32)
    if got is not None:
        return got
    if len(data) == 32:
        return bytes(data)
    if len(data) == 64:
        return bytes(data[:32])
    raise ValueError(
        "private key must be a 32-byte seed (raw or 64-char hex) or PEM")


def parse_public_key(data: bytes) -> bytes:
    """32-byte Ed25519 public key from raw / hex / PEM public (or PEM
    private, whose public half is derived) key material."""
    stripped = data.strip()
    if stripped.startswith(b"-----BEGIN"):
        raw = _pem_to_raw(stripped, private=False)
        if len(raw) != 32:
            raise ValueError("public key must be 32 bytes")
        return raw
    got = _hex_or_none(stripped, 32)
    if got is not None:
        return got
    if len(data) == 32:
        return bytes(data)
    raise ValueError(
        "public key must be 32 bytes (raw or 64-char hex) or PEM")
