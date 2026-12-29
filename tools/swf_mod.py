#!/usr/bin/env python3
"""Apply safe JSON mods to FWS/CWS SWF files without changing tag offsets."""

from __future__ import annotations

import argparse
import json
import struct
import zlib
from pathlib import Path


class SwfError(ValueError):
    pass


def _read_swf(source: Path) -> tuple[bytes, int, bytes]:
    raw = source.read_bytes()
    if len(raw) < 8:
        raise SwfError("SWF file is shorter than its 8-byte header")
    signature = raw[:3]
    if signature not in (b"FWS", b"CWS"):
        raise SwfError(f"Unsupported SWF signature: {signature!r}; ZWS/LZMA is not supported")
    version = raw[3]
    try:
        body = zlib.decompress(raw[8:]) if signature == b"CWS" else raw[8:]
    except zlib.error as exc:
        raise SwfError("Damaged compressed SWF body") from exc
    if not body:
        raise SwfError("SWF body is empty")
    return signature, version, body


def _frame_rate_offset(body: bytes) -> int:
    # RECT is a bit-packed structure followed by FrameRate (UI16) and
    # FrameCount (UI16).  Validate the bit count before reading either field.
    nbits = body[0] >> 3
    if nbits == 0 or nbits > 31:
        raise SwfError(f"Invalid SWF RECT bit width: {nbits}")
    total_bits = 5 + 4 * nbits
    nbytes = (total_bits + 7) // 8
    if nbytes + 4 > len(body):
        raise SwfError("SWF RECT/FrameRate header is truncated")
    return nbytes


def transform_swf(
    source: Path,
    destination: Path,
    *,
    fps: float | None = None,
    replacements: list[dict[str, str]] | None = None,
) -> dict[str, int]:
    signature, version, body = _read_swf(source)
    body = bytearray(body)
    rate_offset = _frame_rate_offset(body)
    replaced_total = 0

    if fps is not None:
        if isinstance(fps, bool) or not isinstance(fps, (int, float)):
            raise SwfError("fps must be a number")
        if not 1 <= float(fps) <= 120:
            raise SwfError("fps must be between 1 and 120")
        # SWF FrameRate is an 8.8 fixed-point little-endian UI16.
        fixed = int(round(float(fps) * 256))
        body[rate_offset] = fixed & 0xFF
        body[rate_offset + 1] = (fixed >> 8) & 0xFF

    for rule in replacements or []:
        try:
            old = rule["from"].encode("utf-8")
            new = rule["to"].encode("utf-8")
        except (KeyError, AttributeError) as exc:
            raise SwfError("Each string replacement needs 'from' and 'to'") from exc
        if len(old) != len(new):
            raise SwfError(
                f"String patch must preserve byte length: {rule.get('from')!r} "
                f"({len(old)} vs {len(new)})"
            )
        count = body.count(old)
        if count:
            body = bytearray(bytes(body).replace(old, new))
            replaced_total += count

    output_body = bytes(body)
    # The header length is the uncompressed length, including the 8-byte header.
    header = signature + bytes([version]) + struct.pack("<I", 8 + len(output_body))
    if signature == b"CWS":
        output = header + zlib.compress(output_body, level=9)
    else:
        # Never write a CWS header around an uncompressed FWS body.
        output = header + output_body
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(output)
    return {"replaced": replaced_total, "bytes": len(output)}


def apply_mod(source: Path, mod_path: Path, destination: Path) -> dict[str, int]:
    try:
        mod = json.loads(mod_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SwfError(f"Cannot read mod JSON: {mod_path}") from exc
    if not isinstance(mod, dict):
        raise SwfError("Mod JSON must contain an object")
    replacements = mod.get("replace_strings", [])
    if not isinstance(replacements, list):
        raise SwfError("replace_strings must be a list")
    result = transform_swf(source, destination, fps=mod.get("fps"), replacements=replacements)
    if result["replaced"]:
        print(f"[mod] Replaced {result['replaced']} string occurrence(s)")
    if mod.get("fps") is not None:
        print(f"[mod] FPS override: {mod['fps']}")
    if mod.get("render_target_fps") is not None:
        print("[mod] render_target_fps is a renderer hint, not an SWF timeline override")
    print(f"[mod] Wrote {destination} ({result['bytes'] / 1024 / 1024:.2f} MB)")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply a GEM JSON mod to a SWF file")
    parser.add_argument("swf", type=Path)
    parser.add_argument("mod", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    try:
        apply_mod(args.swf, args.mod, args.out)
    except (OSError, SwfError) as exc:
        parser.exit(1, f"error: {exc}\n")


if __name__ == "__main__":
    main()
