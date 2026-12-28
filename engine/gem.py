#!/usr/bin/env python3
"""GEM Engine entrypoint.

Cannot be launched directly without a game path argument.
Validates LFG.bin (License For Game) before starting the game.
"""
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

EXPECTED_LICENSE = b"Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"
EXPECTED_SHA256 = hashlib.sha256(EXPECTED_LICENSE).hexdigest()


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def verify_lfg(search_dirs: list[Path]) -> Path | None:
    for d in search_dirs:
        candidate = d / "LFG.bin"
        if candidate.exists():
            data = candidate.read_bytes()
            if data == EXPECTED_LICENSE and hashlib.sha256(data).hexdigest() == EXPECTED_SHA256:
                return candidate
    return None


def find_core(base: Path) -> Path | None:
    meipass = Path(getattr(sys, "_MEIPASS", base))
    for candidate in (
        meipass / "gem_core.exe",
        base / "gem_core.exe",
        base / "runtime" / "engine" / "ruffle.exe",
        base / "ruffle.exe",
    ):
        if candidate.exists():
            return candidate
    return None


def main() -> None:
    if len(sys.argv) < 2:
        print("GEM Engine cannot be launched directly.")
        print("Usage: GEM.exe <path-to-game.w2r-or-game.swf>")
        sys.exit(2)

    base = app_dir()
    target = Path(sys.argv[1]).resolve()
    if not target.exists():
        print(f"[GEM] Game file not found: {target}")
        sys.exit(1)

    lfg = verify_lfg([target.parent, base, base.parent, base.parent.parent])
    if lfg is None:
        print("[GEM] License verification failed: valid LFG.bin is missing or corrupted.")
        if sys.stdin and sys.stdin.isatty():
            input("Press Enter to exit...")
        sys.exit(3)

    if target.suffix.lower() == ".w2r":
        out_dir = base / "runtime" / "game"
        out_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "r") as zf:
            zf.extractall(out_dir)
        target = out_dir / "game" / "game.swf"

    core = find_core(base)
    if core is None:
        print("[GEM] Engine core binary not found.")
        sys.exit(4)

    print(f"[GEM] License OK ({lfg.name})")
    print(f"[GEM] Launching {target}")
    subprocess.Popen([str(core), str(target)])


if __name__ == "__main__":
    main()
