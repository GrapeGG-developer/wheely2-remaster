#!/usr/bin/env python3
"""Patch out dead MochiBot analytics URL from uncompressed SWF body while keeping offsets intact."""
import struct
import sys
import zlib
from pathlib import Path

OLD_URL = b"http://core.mochibot.com/my/core.swf"
# Exact same byte length (36 bytes) harmless placeholder
NEW_URL = b"about:blank#mochibot_removed_by_gem!"
assert len(OLD_URL) == len(NEW_URL)


def patch_swf(src: Path, dst: Path) -> None:
    raw = src.read_bytes()
    sig = raw[:3].decode("ascii")
    ver = raw[3]
    file_len = struct.unpack("<I", raw[4:8])[0]
    body = zlib.decompress(raw[8:]) if sig == "CWS" else raw[8:]

    count = body.count(OLD_URL)
    patched = body.replace(OLD_URL, NEW_URL)
    compressed = zlib.compress(patched, level=9)
    header = b"CWS" + bytes([ver]) + struct.pack("<I", file_len)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(header + compressed)
    print(f"Patched {src} -> {dst} (replaced {count} MochiBot URL reference(s), {dst.stat().st_size/1024/1024:.2f} MB)")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <input.swf> <output.swf>")
        sys.exit(1)
    patch_swf(Path(sys.argv[1]), Path(sys.argv[2]))
