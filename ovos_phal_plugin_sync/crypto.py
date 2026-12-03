"""Sealing a device's file before it leaves the device.

Everything the devices share goes through storage someone else may run (a
cloud drive, a GitHub repository, a Nextcloud), so it is sealed with the
group's secret first: the storage sees only noise, and a file that was
changed or made by anyone without the secret is refused.

Only the standard library is used, so the same code runs on a Raspberry Pi
and in a browser (Pyodide) with nothing native to build:

- two keys from the secret, one to encrypt and one to authenticate
  (HMAC-SHA256 as a key derivation function, as in HKDF's expand step);
- encryption with HMAC-SHA256 in counter mode as the key stream, under a
  fresh random nonce per file;
- encrypt-then-MAC: an HMAC-SHA256 tag over the version, the nonce and the
  ciphertext, checked in constant time before anything is decrypted.

The first byte is the format's version, so it can move to AES-GCM later
(when a browser build has `cryptography`) without breaking older files.
"""
import base64
import hashlib
import hmac
import os
import secrets

VERSION = b"\x01"
NONCE = 16
TAG = 32


class SealError(ValueError):
    """The file was not sealed with this secret, or was changed after."""


def new_secret() -> str:
    """A new group secret: 32 random bytes, as URL-safe text."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


def _key_bytes(secret: str) -> bytes:
    raw = base64.urlsafe_b64decode(secret + "=" * (-len(secret) % 4))
    if len(raw) != 32:
        raise SealError("a secret is 32 bytes")
    return raw


def _keys(secret: str) -> tuple:
    k = _key_bytes(secret)
    enc = hmac.new(k, b"ovos-sync encrypt\x01", hashlib.sha256).digest()
    mac = hmac.new(k, b"ovos-sync authenticate\x01", hashlib.sha256).digest()
    return enc, mac


def _stream(key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    for block in range(0, len(data), 32):
        pad = hmac.new(key, nonce + block.to_bytes(8, "big"), hashlib.sha256).digest()
        chunk = data[block:block + 32]
        out[block:block + len(chunk)] = bytes(a ^ b for a, b in zip(chunk, pad))
    return bytes(out)


def seal(secret: str, plain: bytes) -> bytes:
    enc, mac = _keys(secret)
    nonce = os.urandom(NONCE)
    body = VERSION + nonce + _stream(enc, nonce, plain)
    return body + hmac.new(mac, body, hashlib.sha256).digest()


def unseal(secret: str, sealed: bytes) -> bytes:
    if len(sealed) < 1 + NONCE + TAG or sealed[:1] != VERSION:
        raise SealError("not a sealed file of a known version")
    enc, mac = _keys(secret)
    body, tag = sealed[:-TAG], sealed[-TAG:]
    if not hmac.compare_digest(tag, hmac.new(mac, body, hashlib.sha256).digest()):
        raise SealError("sealed with another secret, or changed")
    nonce = body[1:1 + NONCE]
    return _stream(enc, nonce, body[1 + NONCE:])


def group_id(secret: str) -> str:
    """A name for the group that says nothing about the secret: the folder
    its files go in, so one storage can hold more than one group."""
    return hmac.new(_key_bytes(secret), b"ovos-sync group\x01", hashlib.sha256).hexdigest()[:16]
