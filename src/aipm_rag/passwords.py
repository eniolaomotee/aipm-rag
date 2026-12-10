"""Hashing and checking passwords.

A password is never stored, logged or returned. What is stored is a salted
scrypt hash with its parameters in front, so that the cost can be raised
later and old hashes still be checked:

    scrypt$<log2 N>$<r>$<p>$<salt, base64>$<hash, base64>

scrypt is in Python's standard library (`hashlib.scrypt`), so this adds no
dependency. The cost below is one of OWASP's recommended settings: about
32 MB of memory for each hash. Because of that memory, only a few hashes
are computed at once, whatever the number of requests; the others wait.
"""

import base64
import binascii
import hashlib
import hmac
import secrets
import threading

MIN_LENGTH = 10
MAX_LENGTH = 128

# N = 2**LOG_N. Memory for one hash is about 128 * N * R bytes.
LOG_N = 15
R = 8
P = 3
SALT_BYTES = 16
HASH_BYTES = 32

# What a stored hash may ask of this server when it is checked: a row that
# was tampered with must not be able to make it allocate gigabytes.
MAX_LOG_N = 17
MAX_R = 16
MAX_P = 8

SCHEME = "scrypt"
# Longest text `hash_password` can return, for the column that holds it.
HASH_MAX_LENGTH = 160

# Hashes computed at once in this process.
CONCURRENT_HASHES = 2
_hashing = threading.BoundedSemaphore(CONCURRENT_HASHES)


class WeakPassword(Exception):
    """The password is shorter or longer than allowed."""


def check_strength(password: str) -> None:
    """Length only, in characters. Raises WeakPassword."""

    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise WeakPassword()


def _scrypt(password: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    with _hashing:
        return hashlib.scrypt(
            password.encode("utf-8", "surrogatepass"),
            salt=salt,
            n=2**log_n,
            r=r,
            p=p,
            dklen=HASH_BYTES,
            # OpenSSL refuses above its own default of 32 MB without this.
            maxmem=2 * 128 * 2**log_n * r + 1024 * 1024,
        )


def _encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(password, salt, LOG_N, R, P)

    return f"{SCHEME}${LOG_N}${R}${P}${_encode(salt)}${_encode(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    """Whether `password` is the one `stored` was made from.

    With no stored hash it still computes one, against a hash nobody knows
    the password of, and answers False: an attempt on an address without a
    password then takes as long as one with a wrong password.
    """

    parsed = _parse(stored) if stored else None

    if parsed is None:
        _scrypt(password, _NOBODY_SALT, LOG_N, R, P)

        return False

    log_n, r, p, salt, expected = parsed

    return hmac.compare_digest(_scrypt(password, salt, log_n, r, p), expected)


_NOBODY_SALT = secrets.token_bytes(SALT_BYTES)


def _parse(stored: str) -> tuple[int, int, int, bytes, bytes] | None:
    parts = stored.split("$")

    if len(parts) != 6 or parts[0] != SCHEME:
        return None

    try:
        log_n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4], validate=True)
        expected = base64.b64decode(parts[5], validate=True)
    except (ValueError, binascii.Error):
        return None

    if not (1 <= log_n <= MAX_LOG_N and 1 <= r <= MAX_R and 1 <= p <= MAX_P) or not salt or not expected:
        return None

    return log_n, r, p, salt, expected
