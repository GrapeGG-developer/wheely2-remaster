#!/usr/bin/env python3
"""GEM Engine SWF Mod Patcher — apply JSON mods (FPS override + safe string patches)."""
import argparse
import json
import struct
import zlib
from pathlib import Path


def apply_mod(src: Path, mod_path: Path, dst: Path) -> None:
    mod = json.loads(mod_path.read_text(encoding="utf-8"))
    raw = src.read_bytes()
    sig = raw[:3].decode("ascii")
    ver = raw[3]
    file_len = struct.unpack("<I", raw[4:8])[0]
    body = bytearray(zlib.decompress(raw[8:]) if sig == "CWS" else raw[8:])

    # Locate FrameRate offset right after RECT
    nbits = body[0] >> 3
    total_bits = 5 + 4 * nbits
    nbytes = (total_bits + 7) // 8

    # Optional FPS override (8.8 fixed-point little-endian: frac, int)
    if "fps" in mod and mod["fps"]:
        old_fps = body[nbytes + 1] + body[nbytes] / 256.0
        new_fps = int(mod["fps"])
        body[nbytes] = 0
        body[nbytes + 1] = max(1, min(120, new_fps))
        print(f"[mod] FPS override: {old_fps:.1f} -> {new_fps:.1f}")

    # Optional equal-length string replacements (keeps ABC/tag offsets 100% intact)
    replaced_total = 0
    for rule in mod.get("replace_strings", []):
        old_b = rule["from"].encode("utf-8")
        new_b = rule["to"].encode("utf-8")
        if len(old_b) != len(new_b):
            raise ValueError(f"String patch must preserve byte length: {rule['from']!r} ({len(old_b)} vs {len(new_b)})")
        count = body.count(old_b)
        if count:
            body = bytearray(bytes(body).replace(old_b, new_b))
            replaced_total += count
            print(f"[mod] Replaced {count}x {rule['from']!r} -> {rule['to']!r}")

    compressed = zlib.compress(bytes(body), level=9)
    header = b"CWS" + bytes([ver]) + struct.pack("<I", file_len)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(header + compressed)
    print(f"[mod] Wrote {dst} ({dst.stat().st_size / 1024 / 1024:.2f} MB, {replaced_total} string patch(es))")


def main() -> None:
    p = argparse.ArgumentParser(description="Apply a GEM JSON mod to a SWF file")
    p.add_argument("swf", type=Path)
    p.add_argument("mod", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    apply_mod(args.swf, args.mod, args.out)


if __name__ == "__main__":
    main()
