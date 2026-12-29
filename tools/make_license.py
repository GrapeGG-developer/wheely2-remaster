#!/usr/bin/env python3
"""Create the exact-size, g/s-only License.grp used by Wheely PC."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from engine import pc_license


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=ROOT / "License.grp")
    parser.add_argument("--size", type=int, default=pc_license.LICENSE_SIZE, help="exact file size in bytes (default: 47 MiB)")
    parser.add_argument("--nonce", help="16-byte nonce as 32 hexadecimal characters; omit for a random nonce")
    args = parser.parse_args()
    nonce = bytes.fromhex(args.nonce) if args.nonce else None
    if nonce is not None and len(nonce) != pc_license.GRP_NONCE_SIZE:
        parser.error("--nonce must contain exactly 16 bytes")
    digest = pc_license.create_license(args.output, size=args.size, nonce=nonce)
    if not pc_license.verify_license(args.output, expected_size=args.size):
        raise SystemExit("License self-verification failed")
    data = args.output.read_bytes()
    if len(data) != args.size or data.translate(None, b"gs"):
        raise SystemExit("License alphabet/size self-verification failed")
    print(f"Wrote {args.output} ({len(data)} bytes; {args.size / 1024 / 1024:g} MiB)")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
