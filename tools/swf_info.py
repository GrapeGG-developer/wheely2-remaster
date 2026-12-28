#!/usr/bin/env python3
"""Inspect basic SWF header and tag counts."""
import struct
import sys
import zlib
from pathlib import Path


def inspect_swf(path: Path) -> None:
    data = path.read_bytes()
    sig = data[:3].decode("ascii", errors="replace")
    ver = data[3]
    file_len = struct.unpack("<I", data[4:8])[0]

    if sig == "CWS":
        body = zlib.decompress(data[8:])
    elif sig == "FWS":
        body = data[8:]
    else:
        raise ValueError(f"Unsupported SWF signature: {sig}")

    nbits = body[0] >> 3
    total_bits = 5 + 4 * nbits
    nbytes = (total_bits + 7) // 8

    fr_frac, fr_int = body[nbytes], body[nbytes + 1]
    fps = fr_int + fr_frac / 256.0
    frames = struct.unpack("<H", body[nbytes + 2 : nbytes + 4])[0]

    pos = nbytes + 4
    is_as3 = False
    tag_counts: dict[int, int] = {}
    while pos < len(body):
        th = struct.unpack("<H", body[pos : pos + 2])[0]
        pos += 2
        code = th >> 6
        length = th & 0x3F
        if length == 0x3F:
            length = struct.unpack("<I", body[pos : pos + 4])[0]
            pos += 4
        tag_counts[code] = tag_counts.get(code, 0) + 1
        if code == 69 and length >= 4:
            flags = struct.unpack("<I", body[pos : pos + 4])[0]
            is_as3 = bool(flags & 0x08)
        pos += length
        if code == 0:
            break

    print(f"File:          {path}")
    print(f"Signature:     {sig} (Flash v{ver})")
    print(f"Compressed:    {len(data) / 1024 / 1024:.2f} MB")
    print(f"Uncompressed:  {file_len / 1024 / 1024:.2f} MB")
    print(f"FPS:           {fps}")
    print(f"Total frames:  {frames}")
    print(f"ActionScript3: {is_as3}")
    print(f"Total tags:    {sum(tag_counts.values())}")
    print(f"  DoABC (82):  {tag_counts.get(82, 0)}")
    print(f"  DoAction(12):{tag_counts.get(12, 0)}")
    print(f"  Shapes:      {sum(tag_counts.get(c, 0) for c in (2, 22, 32, 83))}")
    print(f"  Sprites:     {tag_counts.get(39, 0)}")
    print(f"  Bitmaps:     {sum(tag_counts.get(c, 0) for c in (6, 20, 21, 35, 36, 90))}")
    print(f"  Sounds:      {tag_counts.get(14, 0)}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <path/to/game.swf>")
        sys.exit(1)
    inspect_swf(Path(sys.argv[1]))
