#!/usr/bin/env python3
"""License.grp v1: authenticated encryption with a g/s bit representation.

The binary container is encrypted with an HMAC-SHA256 counter stream and
authenticated with HMAC-SHA256.  Each bit of that container is then represented
by one ASCII character: 0 -> 'g', 1 -> 's'.  Thus the complete file contains
only g/s characters and has an exact, predictable size.

This is a client-side license format, not a replacement for server-side DRM.
The key is domain-separated from the legacy LFG key and must be treated as a
client secret by anyone deploying a private build.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import struct
import tempfile
import threading
from pathlib import Path

LFG_KEY = hashlib.sha256(b"GrapeScript-GEM-Engine-LFG-v2-Key").digest()
GRP_KEY = hmac.new(LFG_KEY, b"License.grp/v1", hashlib.sha256).digest()
GRP_MAGIC = b"GRP1\x01"
GRP_NONCE_SIZE = 16
GRP_TAG_SIZE = 32
GRP_HEADER_SIZE = len(GRP_MAGIC) + GRP_NONCE_SIZE + 4
GRP_OVERHEAD = GRP_HEADER_SIZE + GRP_TAG_SIZE
GRP_PAYLOAD = b"Wheely Remastered by GrapeScript Corporation, Powered By GEM Engine"
LICENSE_NAME = "License.grp"
# The user explicitly requested 47 MB.  Use binary MiB consistently with the
# previous 1 GB discussion: 47 * 1024 * 1024 = 49,283,072 bytes.
LICENSE_SIZE = 47 * 1024 * 1024
LICENSE_BINARY_SIZE = LICENSE_SIZE // 8


def _encode_table() -> tuple[bytes, ...]:
    table = []
    for value in range(256):
        table.append(bytes(ord("s") if value & (1 << bit) else ord("g") for bit in range(7, -1, -1)))
    return tuple(table)


_ENCODE_TABLE = _encode_table()
_DECODE_TABLE = {encoded: bytes((value,)) for value, encoded in enumerate(_ENCODE_TABLE)}
# str.translate can expand one hexadecimal digit into four g/s characters.
# This avoids millions of Python-level byte-loop iterations for a 47 MiB file.
_HEX_TO_GS = {
    ord(character): "".join("s" if int(character, 16) & (1 << bit) else "g" for bit in range(3, -1, -1))
    for character in "0123456789abcdef"
}
_GS_TO_BITS = {ord("g"): "0", ord("s"): "1"}


def encode_binary(data: bytes) -> bytes:
    """Represent every bit of data as one g/s character."""
    return data.hex().translate(_HEX_TO_GS).encode("ascii")


def decode_binary(data: bytes) -> bytes:
    """Decode a g/s representation, rejecting any other alphabet or length."""
    if len(data) % 8:
        raise ValueError("GRP encoded length must be divisible by 8")
    if data.translate(None, b"gs"):
        raise ValueError("GRP file contains characters other than g and s")
    # Decode bounded chunks so a 47 MiB input does not require a second huge
    # Unicode string.  Each 8192-character chunk represents 1024 bytes.
    output = bytearray(len(data) // 8)
    chunk_characters = 8192
    output_offset = 0
    for offset in range(0, len(data), chunk_characters):
        chunk = data[offset : offset + chunk_characters]
        if len(chunk) % 8:
            raise ValueError("GRP chunk is not byte aligned")
        bits = chunk.decode("ascii").translate(_GS_TO_BITS)
        chunk_size = len(chunk) // 8
        output[output_offset : output_offset + chunk_size] = int(bits, 2).to_bytes(chunk_size, "big")
        output_offset += chunk_size
    return bytes(output)


def _crypt(data: bytes, nonce: bytes) -> bytes:
    if len(nonce) != GRP_NONCE_SIZE:
        raise ValueError("Invalid GRP nonce size")
    output = bytearray(len(data))
    for offset in range(0, len(data), 32):
        counter = offset // 32
        stream = hmac.new(GRP_KEY, nonce + struct.pack("<I", counter), hashlib.sha256).digest()
        chunk = data[offset : offset + 32]
        output[offset : offset + len(chunk)] = bytes(a ^ b for a, b in zip(chunk, stream))
    return bytes(output)


def _make_binary(plaintext: bytes, nonce: bytes, binary_size: int) -> bytes:
    if len(nonce) != GRP_NONCE_SIZE:
        raise ValueError("Invalid GRP nonce size")
    plaintext_size = binary_size - GRP_OVERHEAD
    if plaintext_size < len(GRP_PAYLOAD):
        raise ValueError("GRP container is too small for the license payload")
    padded = plaintext + bytes(plaintext_size - len(plaintext))
    header = GRP_MAGIC + nonce + struct.pack("<I", len(padded))
    ciphertext = _crypt(padded, nonce)
    tag = hmac.new(GRP_KEY, header + ciphertext, hashlib.sha256).digest()
    result = header + ciphertext + tag
    if len(result) != binary_size:
        raise AssertionError("Internal GRP binary size mismatch")
    return result


def create_license(path: Path, size: int = LICENSE_SIZE, nonce: bytes | None = None) -> str:
    """Create an exact-size License.grp and return its SHA-256."""
    if size <= GRP_OVERHEAD * 8 or size % 8:
        raise ValueError("GRP size must be divisible by 8 and large enough for the payload")
    binary_size = size // 8
    nonce = nonce or secrets.token_bytes(GRP_NONCE_SIZE)
    binary = _make_binary(GRP_PAYLOAD, nonce, binary_size)
    encoded = encode_binary(binary)
    if len(encoded) != size or any(byte not in (ord("g"), ord("s")) for byte in encoded):
        raise AssertionError("Internal GRP encoding mismatch")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return hashlib.sha256(encoded).hexdigest()


def verify_license_bytes(encoded: bytes, expected_size: int = LICENSE_SIZE) -> bool:
    try:
        if len(encoded) != expected_size or len(encoded) % 8:
            return False
        binary = decode_binary(encoded)
        if len(binary) < GRP_OVERHEAD or not binary.startswith(GRP_MAGIC):
            return False
        nonce = binary[len(GRP_MAGIC) : len(GRP_MAGIC) + GRP_NONCE_SIZE]
        plaintext_size = struct.unpack("<I", binary[len(GRP_MAGIC) + GRP_NONCE_SIZE : GRP_HEADER_SIZE])[0]
        if plaintext_size != len(binary) - GRP_OVERHEAD:
            return False
        ciphertext = binary[GRP_HEADER_SIZE:-GRP_TAG_SIZE]
        tag = binary[-GRP_TAG_SIZE:]
        expected_tag = hmac.new(GRP_KEY, binary[:-GRP_TAG_SIZE], hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            return False
        plaintext = _crypt(ciphertext, nonce)
        if not plaintext.startswith(GRP_PAYLOAD):
            return False
        # The remainder is deterministic zero padding, authenticated by the tag.
        return not any(plaintext[len(GRP_PAYLOAD) :])
    except (ValueError, struct.error, IndexError):
        return False


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_license(path: Path, expected_size: int = LICENSE_SIZE) -> bool:
    try:
        path = Path(path)
        if path.stat().st_size != expected_size:
            return False
        return verify_license_bytes(path.read_bytes(), expected_size)
    except (OSError, ValueError):
        return False


def find_license(search_dirs: list[Path], expected_size: int = LICENSE_SIZE) -> Path | None:
    seen: set[Path] = set()
    for directory in search_dirs:
        try:
            directory = directory.resolve()
        except OSError:
            continue
        if directory in seen:
            continue
        seen.add(directory)
        candidate = directory / LICENSE_NAME
        if verify_license(candidate, expected_size):
            return candidate
    return None


class LicenseMonitor:
    """Hash the license periodically and fully verify it whenever it changes."""

    def __init__(self, path: Path, callback, interval: float = 5.0) -> None:
        self.path = Path(path)
        self.callback = callback
        self.interval = max(0.5, interval)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_hash: str | None = None
        self._last_valid = False

    def _hash(self) -> str | None:
        try:
            if not self.path.is_file():
                return None
            return sha256_file(self.path)
        except OSError:
            return None

    def _check(self, force: bool = False) -> bool:
        current_hash = self._hash()
        if not force and current_hash == self._last_hash:
            return self._last_valid
        valid = verify_license(self.path) if current_hash is not None else False
        self._last_hash = current_hash
        self._last_valid = valid
        self.callback(valid)
        return valid

    def start(self) -> None:
        if self._thread is not None:
            return
        self._last_hash = None
        self._last_valid = False
        self._thread = threading.Thread(target=self._run, name="license-monitor", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        # Do the first full authentication off the GUI thread.  Subsequent
        # passes hash the file and only decrypt when its hash changes.
        while True:
            try:
                self._check(force=self._last_hash is None)
            except Exception:
                # A monitor must never crash the application; the next pass
                # will retry and report a changed/invalid file.
                pass
            if self._stop.wait(self.interval):
                return

    def check_now(self) -> bool:
        return self._check(force=True)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
