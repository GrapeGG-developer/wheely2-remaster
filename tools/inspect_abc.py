#!/usr/bin/env python3
"""Minimal AVM2 (ABC) constant-pool string inspector."""
import re
import struct
import sys
from pathlib import Path


def read_u30(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    for _ in range(5):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return result, pos


def extract_strings(abc_path: Path) -> list[str]:
    data = abc_path.read_bytes()
    minor, major = struct.unpack("<HH", data[:4])
    pos = 4

    # ints
    int_count, pos = read_u30(data, pos)
    for _ in range(max(0, int_count - 1)):
        _, pos = read_u30(data, pos)
    # uints
    uint_count, pos = read_u30(data, pos)
    for _ in range(max(0, uint_count - 1)):
        _, pos = read_u30(data, pos)
    # doubles
    double_count, pos = read_u30(data, pos)
    if double_count > 1:
        pos += 8 * (double_count - 1)
    # strings
    str_count, pos = read_u30(data, pos)
    strings: list[str] = []
    for _ in range(max(0, str_count - 1)):
        ln, pos = read_u30(data, pos)
        s = data[pos : pos + ln].decode("utf-8", errors="replace")
        pos += ln
        strings.append(s)
    return strings


def main() -> None:
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <file.abc>")
        sys.exit(1)
    path = Path(sys.argv[1])
    strings = extract_strings(path)
    print(f"=== {path.name}: {len(strings)} strings ===")
    level_like = sorted({s for s in strings if re.search(r"^(Level|lvl|Stage|Map|Wheel|Car)", s, re.I) and len(s) < 40})
    pkg_like = sorted({s for s in strings if re.match(r"^[a-z]{2,}\.[a-zA-Z0-9_.]+$", s) and len(s) < 60})
    print(f"Packages/namespaces ({len(pkg_like)}): {pkg_like[:25]}")
    print(f"Level/Car/Wheel symbols ({len(level_like)}): {level_like[:35]}")


if __name__ == "__main__":
    main()
