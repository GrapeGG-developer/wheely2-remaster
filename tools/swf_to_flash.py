#!/usr/bin/env python3
"""Convert a legacy .swf file into the modern .flash container for GEM Engine."""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def convert(swf_path: Path, out_path: Path, title: str, version: str, fps: int, width: int, height: int, compat_mode: str = "legacy_swf", render_target_fps: int = 60) -> None:
    if not 1 <= fps <= 120 or not 1 <= render_target_fps <= 240:
        raise ValueError("Invalid timeline or render-target FPS")
    swf_data = swf_path.read_bytes()
    manifest = {
        "format": "flash",
        "format_version": 1,
        "engine": "GEM Engine",
        "vendor": "GrapeScript© Corporation",
        "id": out_path.stem,
        "title": title,
        "version": version,
        "entry": "core/game.swf",
        "compat_mode": compat_mode,
        "display": {
            "width": width,
            "height": height,
            "fps": fps,
            "render_target_fps": render_target_fps,
            "scale_mode": "show_all",
            "msaa": 4,
            "backend": "auto",
        },
        "mods_enabled": True,
        "debug_panel": True,
        "files": {
            "core/game.swf": {
                "size": len(swf_data),
                "sha256": sha256_bytes(swf_data),
            }
        },
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("gem.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        zf.writestr("core/game.swf", swf_data)
    print(f"Converted {swf_path} -> {out_path} ({out_path.stat().st_size / 1024 / 1024:.2f} MB, FPS={fps})")


def main() -> None:
    p = argparse.ArgumentParser(description="Convert .swf to GEM Engine .flash format")
    p.add_argument("swf", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--title", default="Wheely 2 Remastered")
    p.add_argument("--version", default="0.2.0")
    p.add_argument("--fps", type=int, default=35, help="Native SWF timeline rate")
    p.add_argument("--render-target-fps", type=int, default=60)
    p.add_argument("--width", type=int, default=640)
    p.add_argument("--height", type=int, default=480)
    p.add_argument("--compat", choices=("legacy_swf", "nextgen"), default="legacy_swf")
    args = p.parse_args()
    convert(args.swf, args.out, args.title, args.version, args.fps, args.width, args.height, args.compat, args.render_target_fps)


if __name__ == "__main__":
    main()
