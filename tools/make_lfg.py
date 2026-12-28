#!/usr/bin/env python3
"""Generate LFG.bin (License For Game) and print its SHA-256."""
import hashlib
from pathlib import Path

LICENSE_TEXT = "Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"


def write_lfg(out_path: Path) -> str:
    payload = LICENSE_TEXT.encode("utf-8")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    print(f"Wrote {out_path} ({len(payload)} bytes), SHA-256: {digest}")
    return digest


if __name__ == "__main__":
    write_lfg(Path("LFG.bin"))
