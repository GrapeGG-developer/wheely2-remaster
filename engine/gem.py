#!/usr/bin/env python3
"""GEM Engine entrypoint (validates encrypted LFG.bin v2 + launches core)."""
import hashlib
import hmac
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

LFG_MAGIC = b"GEMLFG\x01"
LFG_KEY = hashlib.sha256(b"GrapeScript-GEM-Engine-LFG-v2-Key").digest()
EXPECTED_LICENSE = b"Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"


def _xor_stream(data: bytes, key: bytes) -> bytes:
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def verify_lfg_blob(blob: bytes) -> bool:
    if len(blob) < len(LFG_MAGIC) + 2 + 32 or blob[: len(LFG_MAGIC)] != LFG_MAGIC:
        return False
    enc_len = struct.unpack("<H", blob[len(LFG_MAGIC) : len(LFG_MAGIC) + 2])[0]
    if len(blob) != len(LFG_MAGIC) + 2 + enc_len + 32:
        return False
    body = blob[: len(LFG_MAGIC) + 2 + enc_len]
    enc = blob[len(LFG_MAGIC) + 2 : len(LFG_MAGIC) + 2 + enc_len]
    mac = blob[len(LFG_MAGIC) + 2 + enc_len :]
    expected_mac = hmac.new(LFG_KEY, body, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected_mac):
        return False
    return _xor_stream(enc, LFG_KEY) == EXPECTED_LICENSE


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def verify_lfg(search_dirs: list[Path]) -> Path | None:
    for d in search_dirs:
        candidate = d / "LFG.bin"
        if candidate.exists() and verify_lfg_blob(candidate.read_bytes()):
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
        print("[GEM] License verification failed: valid encrypted LFG.bin v2 is missing or corrupted.")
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

    print(f"[GEM] License v2 HMAC-SHA256 OK ({lfg})")
    print(f"[GEM] Launching {target}")
    for backend in ("vulkan", "dx12", "gl"):
        res = subprocess.run([str(core), "--graphics", backend, str(target)], check=False)
        if res.returncode == 0:
            break
        print(f"[GEM] Backend '{backend}' exited with code {res.returncode}, trying fallback...")


if __name__ == "__main__":
    main()
