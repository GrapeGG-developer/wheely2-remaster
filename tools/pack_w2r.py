#!/usr/bin/env python3
"""Pack and verify .w2r (Wheely 2 Remaster) packages."""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pack(swf_path: Path, out_path: Path, version: str, min_engine: str, fps: int) -> None:
    swf_data = swf_path.read_bytes()
    manifest = {
        "format": "w2r",
        "format_version": 1,
        "id": "wheely2-remaster",
        "name": "Wheely 2 Remaster",
        "version": version,
        "min_engine_version": min_engine,
        "entry": "game/game.swf",
        "target_fps": fps,
        "files": {
            "game/game.swf": {
                "size": len(swf_data),
                "sha256": sha256_bytes(swf_data),
            }
        },
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        zf.writestr("game/game.swf", swf_data)
    print(f"Packed {out_path} ({out_path.stat().st_size / 1024 / 1024:.2f} MB)")


def verify(w2r_path: Path) -> None:
    with zipfile.ZipFile(w2r_path, "r") as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest.get("format") == "w2r", "Invalid format"
        for rel, meta in manifest.get("files", {}).items():
            data = zf.read(rel)
            assert len(data) == meta["size"], f"Size mismatch for {rel}"
            assert sha256_bytes(data) == meta["sha256"], f"SHA-256 mismatch for {rel}"
    print(f"OK: {w2r_path} v{manifest['version']} ({len(manifest['files'])} file(s) verified)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Wheely 2 Remaster .w2r packager")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pack = sub.add_parser("pack")
    p_pack.add_argument("swf", type=Path)
    p_pack.add_argument("out", type=Path)
    p_pack.add_argument("--version", default="0.1.0")
    p_pack.add_argument("--min-engine", default="0.1.0")
    p_pack.add_argument("--fps", type=int, default=35)

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("w2r", type=Path)

    args = parser.parse_args()
    if args.cmd == "pack":
        pack(args.swf, args.out, args.version, args.min_engine, args.fps)
    else:
        verify(args.w2r)


if __name__ == "__main__":
    main()
