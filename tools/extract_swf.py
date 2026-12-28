#!/usr/bin/env python3
"""Extract DoABC blocks and basic metadata from an AS3 SWF file."""
import json
import struct
import sys
import zlib
from pathlib import Path


def extract_doabc(swf_path: Path, out_dir: Path) -> None:
    data = swf_path.read_bytes()
    sig = data[:3].decode("ascii", errors="replace")
    if sig == "CWS":
        body = zlib.decompress(data[8:])
    elif sig == "FWS":
        body = data[8:]
    else:
        raise ValueError(f"Unsupported SWF signature: {sig}")

    nbits = body[0] >> 3
    total_bits = 5 + 4 * nbits
    nbytes = (total_bits + 7) // 8
    pos = nbytes + 4

    out_dir.mkdir(parents=True, exist_ok=True)
    abc_entries = []
    idx = 0

    while pos < len(body):
        th = struct.unpack("<H", body[pos : pos + 2])[0]
        pos += 2
        code = th >> 6
        length = th & 0x3F
        if length == 0x3F:
            length = struct.unpack("<I", body[pos : pos + 4])[0]
            pos += 4
        payload = body[pos : pos + length]
        pos += length

        if code == 82:  # DoABC
            flags = struct.unpack("<I", payload[:4])[0]
            nul = payload.index(b"\x00", 4)
            name = payload[4:nul].decode("utf-8", errors="replace") or f"abc_{idx}"
            abc_bytes = payload[nul + 1 :]
            safe_name = f"{idx:02d}_{name.replace('/', '_')}.abc"
            (out_dir / safe_name).write_bytes(abc_bytes)
            abc_entries.append({
                "index": idx,
                "name": name,
                "flags": flags,
                "file": safe_name,
                "size": len(abc_bytes),
            })
            idx += 1
        elif code == 0:
            break

    (out_dir / "index.json").write_text(
        json.dumps(abc_entries, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"Extracted {len(abc_entries)} DoABC block(s) to {out_dir}")
    for e in abc_entries:
        print(f"  - {e['file']} ({e['size'] / 1024:.1f} KB, name='{e['name']}')")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <game.swf> <out_dir>")
        sys.exit(1)
    extract_doabc(Path(sys.argv[1]), Path(sys.argv[2]))
