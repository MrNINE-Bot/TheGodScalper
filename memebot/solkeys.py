"""Pure-Python Solana keys: base58, ed25519 signing, program addresses, tx signing.

Replaces the compiled `solders` package, whose DLL some Windows PCs block
(Smart App Control / Application Control policy). Plain Python is never blocked.
ed25519 follows RFC 8032; signatures are deterministic, so they are byte-for-byte
the same as any other correct implementation (tests compare against solders).
"""
from __future__ import annotations

import hashlib
import json

# ---------------------------------------------------------------------------
# base58
# ---------------------------------------------------------------------------
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_IDX = {c: i for i, c in enumerate(_B58)}


def b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    out = []
    while n:
        n, r = divmod(n, 58)
        out.append(_B58[r])
    pad = len(b) - len(b.lstrip(b"\0"))
    return "1" * pad + "".join(reversed(out))


def b58decode(s: str) -> bytes:
    n = 0
    for c in s:
        n = n * 58 + _B58_IDX[c]          # KeyError on invalid characters
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\0" * pad + body


# ---------------------------------------------------------------------------
# ed25519 (RFC 8032)
# ---------------------------------------------------------------------------
_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _recover_x(y: int, sign: int) -> int | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mul(s: int, pt):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _compress(pt) -> bytes:
    zi = pow(pt[2], _P - 2, _P)
    x, y = pt[0] * zi % _P, pt[1] * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def is_on_curve(b: bytes) -> bool:
    y = int.from_bytes(b, "little")
    sign = y >> 255
    return _recover_x(y & ((1 << 255) - 1), sign) is not None


def _expand(seed: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def _hq(*parts: bytes) -> int:
    return int.from_bytes(hashlib.sha512(b"".join(parts)).digest(), "little") % _Q


class Keypair:
    """An ed25519 wallet key (32-byte seed)."""

    def __init__(self, seed: bytes):
        if len(seed) != 32:
            raise ValueError("seed must be 32 bytes")
        self._seed = bytes(seed)
        self._a, self._prefix = _expand(self._seed)
        self.public = _compress(_mul(self._a, _G))

    @classmethod
    def from_secret(cls, secret64: bytes) -> "Keypair":
        """64 bytes = seed + public key (Phantom / Solana CLI format)."""
        if len(secret64) != 64:
            raise ValueError("secret key must be 64 bytes")
        kp = cls(secret64[:32])
        if kp.public != bytes(secret64[32:]):
            raise ValueError("secret key does not match its public key")
        return kp

    def pubkey(self) -> str:
        return b58encode(self.public)

    def sign(self, msg: bytes) -> bytes:
        r = _hq(self._prefix, msg)
        R = _compress(_mul(r, _G))
        s = (r + _hq(R, self.public, msg) * self._a) % _Q
        return R + s.to_bytes(32, "little")

    def __repr__(self):                    # never print the secret
        return f"Keypair({self.pubkey()})"


def load_keypair(secret: str) -> Keypair:
    """Phantom-style base58 private key or a Solana CLI / Solflare [1,2,...] array."""
    secret = secret.strip()
    raw = bytes(json.loads(secret)) if secret.startswith("[") else b58decode(secret)
    return Keypair.from_secret(raw)


# ---------------------------------------------------------------------------
# Program addresses and transactions
# ---------------------------------------------------------------------------
def find_program_address(seeds: list[bytes], program_id: bytes) -> tuple[bytes, int]:
    for bump in range(255, -1, -1):
        h = hashlib.sha256(b"".join(seeds) + bytes([bump]) + program_id
                           + b"ProgramDerivedAddress").digest()
        if not is_on_curve(h):
            return h, bump
    raise ValueError("no program address found")


def _shortvec(b: bytes, o: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        x = b[o]
        o += 1
        n |= (x & 0x7F) << shift
        if not x & 0x80:
            return n, o
        shift += 7


def sign_transaction(raw: bytes, kp: Keypair) -> bytes:
    """Put kp's signature into its slot of a serialized (legacy or v0) transaction."""
    nsig, off = _shortvec(raw, 0)
    msg = raw[off + 64 * nsig:]
    i = 1 if msg[0] & 0x80 else 0               # v0 messages start with a version byte
    nreq = msg[i]
    nkeys, k = _shortvec(msg, i + 3)
    keys = [msg[k + 32 * j:k + 32 * j + 32] for j in range(min(nkeys, nreq))]
    if kp.public not in keys:
        raise ValueError("this wallet is not a signer of the transaction")
    idx = keys.index(kp.public)
    if idx >= nsig:
        raise ValueError("transaction has no slot for this signature")
    at = off + 64 * idx
    return raw[:at] + kp.sign(msg) + raw[at + 64:]


def signatures(raw: bytes) -> list[str]:
    """The signatures of a serialized transaction. The first one is its name on the blockchain."""
    n, at = _shortvec(raw, 0)
    return [b58encode(raw[at + 64 * k:at + 64 * k + 64]) for k in range(n)]
