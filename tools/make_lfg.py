#!/usr/bin/env python3
"""Generate encrypted & authenticated LFG.bin (License For Game) v2."""
import hashlib
import hmac
import struct
from pathlib import Path

MAGIC = b"GEMLFG\x01"
KEY = hashlib.sha256(b"GrapeScript-GEM-Engine-LFG-v2-Key").digest()
LICENSE_TEXT = b"Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"


def xor_stream(data: bytes, key: bytes) -> bytes:
    out = bytearray(len(data))
    for i, b in enumerate(data):
        out[i] = b ^ key[i % len(key)]
    return bytes(out)


def write_lfg(out_path: Path) -> str:
    enc = xor_stream(LICENSE_TEXT, KEY)
    mac = hmac.new(KEY, MAGIC + struct.pack("<H", len(enc)) + enc, hashlib.sha256).digest()
    blob = MAGIC + struct.pack("<H", len(enc)) + enc + mac
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(blob)
    digest = hashlib.sha256(blob).hexdigest()
    print(f"Wrote encrypted {out_path} ({len(blob)} bytes), SHA-256: {digest}")
    return digest


def verify_lfg(blob: bytes) -> bool:
    if len(blob) < len(MAGIC) + 2 + 32:
        return False
    if blob[: len(MAGIC)] != MAGIC:
        return False
    enc_len = struct.unpack("<H", blob[len(MAGIC) : len(MAGIC) + 2])[0]
    if len(blob) != len(MAGIC) + 2 + enc_len + 32:
        return False
    body = blob[: len(MAGIC) + 2 + enc_len]
    enc = blob[len(MAGIC) + 2 : len(MAGIC) + 2 + enc_len]
    mac = blob[len(MAGIC) + 2 + enc_len :]
    expected_mac = hmac.new(KEY, body, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected_mac):
        return False
    return xor_stream(enc, KEY) == LICENSE_TEXT


if __name__ == "__main__":
    p = Path("LFG.bin")
    write_lfg(p)
    assert verify_lfg(p.read_bytes()), "Self-verification failed!"
    print("Self-verification: OK")
