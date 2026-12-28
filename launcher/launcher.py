#!/usr/bin/env python3
"""Wheely 2 Remaster Launcher (Windows 10) with GitHub Releases auto-updater."""
import hashlib
import json
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "runtime"
STATE_FILE = DATA_DIR / "state.json"
MANIFEST_URL = (
    "https://raw.githubusercontent.com/GrapeGG-developer/wheely2-remaster/main/updater/manifest.json"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"engine_version": "0.0.0", "game_version": "0.0.0"}


def save_state(state: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def download_file(url: str, dest: Path, expected_sha256: str = "") -> None:
    print(f"[updater] Downloading {url} ...")
    dest.parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(url, dest)
    if expected_sha256:
        actual = sha256_file(dest)
        if actual.lower() != expected_sha256.lower():
            dest.unlink(missing_ok=True)
            raise ValueError(f"SHA-256 mismatch: expected {expected_sha256}, got {actual}")


def check_and_update() -> dict:
    state = load_state()
    print("[updater] Checking for updates...")
    with urllib.request.urlopen(MANIFEST_URL, timeout=10) as resp:
        manifest = json.loads(resp.read().decode("utf-8"))

    remote_engine = manifest["engine"]
    remote_game = manifest["game"]

    if remote_engine["version"] != state.get("engine_version") and remote_engine.get("url"):
        print(f"[updater] Engine update: {state.get('engine_version')} -> {remote_engine['version']}")
        eng_url = remote_engine["url"]
        eng_dir = DATA_DIR / "engine"
        eng_dir.mkdir(parents=True, exist_ok=True)
        try:
            if eng_url.lower().endswith(".exe"):
                dest = eng_dir / "GEM.exe"
                download_file(eng_url, dest, remote_engine.get("sha256", ""))
            else:
                eng_zip = DATA_DIR / "downloads" / "engine.zip"
                download_file(eng_url, eng_zip, remote_engine.get("sha256", ""))
                if eng_dir.exists():
                    shutil.rmtree(eng_dir)
                with zipfile.ZipFile(eng_zip, "r") as zf:
                    zf.extractall(eng_dir)
            state["engine_version"] = remote_engine["version"]
            save_state(state)
        except Exception as exc:
            print(f"[updater] Engine update skipped: {exc}")

    if remote_game["version"] != state.get("game_version") and remote_game.get("url"):
        print(f"[updater] Game update: {state.get('game_version')} -> {remote_game['version']}")
        pkg = DATA_DIR / "downloads" / "game.w2r"
        try:
            download_file(remote_game["url"], pkg, remote_game.get("sha256", ""))
            game_dir = DATA_DIR / "game"
            if game_dir.exists():
                shutil.rmtree(game_dir)
            with zipfile.ZipFile(pkg, "r") as zf:
                zf.extractall(game_dir)
            state["game_version"] = remote_game["version"]
            save_state(state)
        except Exception as exc:
            print(f"[updater] Game update skipped: {exc}")

    return state


def find_engine() -> Path | None:
    for candidate in (
        DATA_DIR / "engine" / "GEM.exe",
        APP_DIR / "GEM.exe",
        DATA_DIR / "engine" / "ruffle.exe",
        APP_DIR / "ruffle.exe",
    ):
        if candidate.exists():
            return candidate
    return None


def main() -> None:
    try:
        check_and_update()
    except Exception as exc:
        print(f"[updater] Offline or check failed: {exc}")

    engine = find_engine()
    swf = DATA_DIR / "game" / "game" / "game.swf"
    if not swf.exists():
        # Check for a local .w2r package next to the executable
        local_w2r = sorted(APP_DIR.glob("*.w2r"))
        if local_w2r:
            game_dir = DATA_DIR / "game"
            game_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(local_w2r[-1], "r") as zf:
                zf.extractall(game_dir)
    if not swf.exists():
        for candidate in (
            APP_DIR / "game.swf",
            APP_DIR / "wheely-21.swf",
            APP_DIR.parent / "assets" / "wheely-21.swf",
        ):
            if candidate.exists():
                swf = candidate
                break

    if engine is None or not swf.exists():
        print("[launcher] Missing required files:")
        print(f"  GEM.exe:  {engine or 'missing'}")
        print(f"  game.swf: {swf if swf.exists() else 'missing'}")
        print(f"  Put GEM.exe, LFG.bin and wheely2-*.w2r (or game.swf) in: {APP_DIR}")
        if sys.stdin and sys.stdin.isatty():
            input("Press Enter to exit...")
        sys.exit(1)

    print(f"[launcher] Starting {swf} with {engine} ...")
    subprocess.Popen([str(engine), str(swf)])


if __name__ == "__main__":
    main()
