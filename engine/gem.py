#!/usr/bin/env python3
"""GEM Engine entrypoint.

Validates the encrypted 47 MiB License.grp file, unpacks W2R/Flash containers
safely, and starts the native GEM core without creating a console window.  The
core output is collected so startup graphics failures can be reported safely.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import platform
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath

# The source tree and PyInstaller both use the engine package.  The fallback
# keeps direct ``python engine/gem.py`` invocation working as well.
try:
    from engine import pc_license
except ImportError:  # pragma: no cover - direct script execution fallback
    import sys as _sys
    _ROOT = Path(__file__).resolve().parent.parent
    if str(_ROOT) not in _sys.path:
        _sys.path.insert(0, str(_ROOT))
    from engine import pc_license

import pc_update

LFG_MAGIC = b"GEMLFG\x01"
LFG_KEY = hashlib.sha256(b"GrapeScript-GEM-Engine-LFG-v2-Key").digest()
EXPECTED_LICENSE = b"Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"


class GemError(Exception):
    """An error that should be shown to the user without a traceback."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def _xor_stream(data: bytes, key: bytes) -> bytes:
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def verify_lfg_blob(blob: bytes) -> bool:
    """Verify the v2 header, payload length, HMAC, and payload."""
    header_len = len(LFG_MAGIC) + 2
    if len(blob) < header_len + 32 or blob[: len(LFG_MAGIC)] != LFG_MAGIC:
        return False
    enc_len = struct.unpack("<H", blob[len(LFG_MAGIC) : header_len])[0]
    if len(blob) != header_len + enc_len + 32:
        return False
    body = blob[: header_len + enc_len]
    enc = blob[header_len : header_len + enc_len]
    mac = blob[header_len + enc_len :]
    expected_mac = hmac.new(LFG_KEY, body, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected_mac):
        return False
    return hmac.compare_digest(_xor_stream(enc, LFG_KEY), EXPECTED_LICENSE)


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        directory = Path(sys.executable).resolve().parent
        # The stable updater installs GEM.exe in runtime/engine.  In that
        # layout the installation root is two levels above the executable;
        # treating runtime/engine as the root would hide License.grp and
        # redirect runtime/game and runtime/flash to the wrong directory.
        if directory.name.lower() == "engine" and directory.parent.name.lower() == "runtime":
            return directory.parent.parent
        return directory
    # When running from a source checkout, gem.py lives in engine/.
    return Path(__file__).resolve().parent.parent


def verify_lfg(search_dirs: list[Path]) -> Path | None:
    """Find and authenticate the mandatory License.grp (legacy LFG is ignored)."""
    return pc_license.find_license(search_dirs)


def verify_license(search_dirs: list[Path]) -> Path | None:
    return verify_lfg(search_dirs)


def find_core(base: Path) -> Path | None:
    meipass = Path(getattr(sys, "_MEIPASS", base))
    candidates = (
        meipass / "gem_core.exe",
        meipass / "gem_core",
        base / "gem_core.exe",
        base / "gem_core",
        base / "runtime" / "engine" / "gem_core.exe",
        base / "runtime" / "engine" / "ruffle.exe",
        base / "ruffle.exe",
    )
    for candidate in candidates:
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:
            continue
    return None


def _archive_name(info: zipfile.ZipInfo) -> PurePosixPath:
    # ZIP specifications use '/', but reject backslash traversal as well.
    name = info.filename.replace("\\", "/")
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts:
        raise GemError(f"Unsafe path in package: {info.filename!r}")
    if path.parts and (":" in path.parts[0] or path.parts[0] == ""):
        raise GemError(f"Unsafe path in package: {info.filename!r}")
    mode = info.external_attr >> 16
    if stat.S_ISLNK(mode):
        raise GemError(f"Symbolic links are not allowed in packages: {info.filename!r}")
    return path


def _extract_zip_members(archive: zipfile.ZipFile, destination: Path) -> None:
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    for info in archive.infolist():
        relative = _archive_name(info)
        target = destination.joinpath(*relative.parts).resolve()
        if target != destination and destination not in target.parents:
            raise GemError(f"Package entry escapes destination: {info.filename!r}")
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info, "r") as source, target.open("wb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)


def extract_zip_safely(archive_path: Path, destination: Path) -> None:
    """Extract into a temporary directory and replace destination only on success."""
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent))
    backup: Path | None = None
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            _extract_zip_members(archive, temporary)
        if destination.exists():
            backup = destination.with_name(f".{destination.name}.backup-{os.getpid()}")
            if backup.exists():
                shutil.rmtree(backup)
            destination.replace(backup)
        try:
            temporary.replace(destination)
        except Exception:
            if backup is not None and backup.exists() and not destination.exists():
                backup.replace(destination)
            raise
        if backup is not None:
            shutil.rmtree(backup)
    except (zipfile.BadZipFile, OSError, GemError) as exc:
        shutil.rmtree(temporary, ignore_errors=True)
        if isinstance(exc, GemError):
            raise
        raise GemError(f"Cannot unpack {archive_path.name}: {exc}") from exc
    except Exception as exc:
        shutil.rmtree(temporary, ignore_errors=True)
        raise GemError(f"Cannot unpack {archive_path.name}: {exc}") from exc


def _read_manifest(archive: zipfile.ZipFile, name: str) -> dict:
    try:
        manifest = json.loads(archive.read(name).decode("utf-8"))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GemError(f"Invalid {name} in {archive.filename}") from exc
    if not isinstance(manifest, dict):
        raise GemError(f"Invalid {name} in {archive.filename}")
    return manifest


def _verify_manifest_entry(archive: zipfile.ZipFile, manifest: dict, entry: str) -> None:
    if not entry or PurePosixPath(entry).is_absolute() or ".." in PurePosixPath(entry).parts:
        raise GemError(f"Invalid package entry: {entry!r}")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise GemError("Package manifest has no valid files table")
    metadata = files.get(entry)
    if not isinstance(metadata, dict):
        raise GemError(f"Package manifest does not describe {entry}")
    try:
        data = archive.read(entry)
    except KeyError as exc:
        raise GemError(f"Package entry is missing: {entry}") from exc
    if "size" in metadata and len(data) != metadata["size"]:
        raise GemError(f"Size mismatch for {entry}")
    expected = metadata.get("sha256")
    if expected and not hmac.compare_digest(hashlib.sha256(data).hexdigest(), str(expected).lower()):
        raise GemError(f"SHA-256 mismatch for {entry}")


def unpack_w2r(package: Path, destination: Path) -> Path:
    try:
        return pc_update.extract_w2r_package(package, destination)
    except pc_update.UpdateError as exc:
        raise GemError(str(exc)) from exc


def unpack_flash(package: Path, destination: Path) -> tuple[Path, dict]:
    try:
        return pc_update.extract_flash_package(package, destination)
    except pc_update.UpdateError as exc:
        raise GemError(str(exc)) from exc


def validate_swf(path: Path) -> None:
    try:
        with path.open("rb") as stream:
            header = stream.read(8)
    except OSError as exc:
        raise GemError(f"Cannot read game file: {path}") from exc
    if len(header) != 8 or header[:3] not in (b"FWS", b"CWS", b"ZWS"):
        raise GemError(f"Invalid SWF header: {path.name}")


def _default_backends() -> tuple[str, ...]:
    # DX12 avoids the Vulkan driver failure seen in remote-desktop sessions.
    if platform.system() == "Windows":
        return ("dx12", "gl", "vulkan")
    return ("vulkan", "gl")


def _graphics_failure(output: str) -> bool:
    text = output.lower()
    markers = (
        "no compatible graphics",
        "graphics device",
        "gui controller should be created",
        "couldn't create wgpu rendering backend",
        "vulkan",
        "wgpu",
    )
    return any(marker in text for marker in markers)


def _emit(message: str) -> None:
    """Write diagnostics without requiring a console (Pythonw has no stdout)."""
    try:
        if sys.stdout is not None:
            print(message, end="" if message.endswith("\n") else "\n")
            sys.stdout.flush()
    except (AttributeError, OSError, ValueError):
        pass
    try:
        log_dir = app_dir() / "runtime"
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "gem.log").open("a", encoding="utf-8") as stream:
            stream.write(message + ("" if message.endswith("\n") else "\n"))
    except OSError:
        pass


def windows_no_console_kwargs() -> dict:
    if os.name != "nt":
        return {}
    # CREATE_NO_WINDOW prevents a new console.  stdout remains a PIPE in
    # _run_core, which also stops the Rust core's AttachConsole parent fallback.
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def _run_core(core: Path, target: Path, backend: str, extra_args: list[str], cwd: Path) -> tuple[int, str, float]:
    command = [str(core), "--graphics", backend, *extra_args, str(target)]
    started = time.monotonic()
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            check=False,
            **windows_no_console_kwargs(),
        )
    except OSError as exc:
        raise GemError(f"Cannot start GEM core: {exc}") from exc
    output = result.stdout or ""
    if output:
        _emit(output if output.endswith("\n") else output + "\n")
    return result.returncode, output, time.monotonic() - started


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="GEM.exe", description="GEM Engine game launcher")
    parser.add_argument("target", type=Path, help="game.swf, game.w2r, or game.flash")
    parser.add_argument("--graphics", choices=("auto", "dx12", "gl", "vulkan"), default="auto")
    parser.add_argument("--mode", choices=("legacy_swf", "flash_ultra"), default="legacy_swf")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    base = app_dir()
    try:
        target = args.target.expanduser().resolve()
        if not target.is_file():
            raise GemError(f"Game file not found: {target}")

        # Only the game directory and the installation directory are trusted.
        # Never search cwd or arbitrary ancestors for a license.
        license_path = verify_lfg((target.parent, base, base / "runtime"))
        if license_path is None:
            raise GemError("License verification failed: valid License.grp is missing, corrupted, or not exactly 47 MiB.", 3)

        display_args: list[str] = []
        suffix = target.suffix.lower()
        if suffix == ".w2r":
            game_dir = base / "runtime" / "game"
            target = unpack_w2r(target, game_dir)
        elif suffix == ".flash":
            flash_dir = base / "runtime" / "flash"
            target, manifest = unpack_flash(target, flash_dir)
            if args.mode == "flash_ultra":
                display = manifest.get("display", {})
                if isinstance(display, dict):
                    # Width/height are safe display hints.  Do not use --frame-rate:
                    # overriding the SWF timeline rate changes gameplay speed.
                    for key, option in (("width", "--width"), ("height", "--height")):
                        value = display.get(key)
                        if isinstance(value, (int, float)) and value > 0:
                            display_args.extend((option, str(int(value))))
        else:
            validate_swf(target)

        if not target.is_file():
            raise GemError(f"Packaged game entry is missing: {target}")
        validate_swf(target)
        core = find_core(base)
        if core is None:
            raise GemError("Engine core binary not found.", 4)

        _emit(f"[GEM] License.grp encrypted/HMAC OK ({license_path})")
        _emit(f"[GEM] Launching {target}")
        backends = (args.graphics,) if args.graphics != "auto" else _default_backends()
        last_code = 1
        for index, backend in enumerate(backends):
            try:
                code, output, elapsed = _run_core(core, target, backend, display_args, base)
            except GemError as exc:
                _emit(f"[GEM] {exc}")
                return exc.code
            last_code = code or 1
            if code == 0:
                return 0
            # Retry only likely startup/graphics failures.  A later game crash
            # must not cause a loop of identical launches.
            startup_failure = elapsed < 15 and not output.strip()
            if index + 1 < len(backends) and (_graphics_failure(output) or startup_failure):
                _emit(f"[GEM] Backend '{backend}' failed; trying {backends[index + 1]}...")
                continue
            _emit(f"[GEM] GEM core exited with code {code} (backend: {backend}).")
            return code if code > 0 else 1
        _emit("[GEM] All available graphics backends failed.")
        return last_code or 1
    except GemError as exc:
        _emit(f"[GEM] ERROR: {exc}")
        return exc.code
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        _emit(f"[GEM] ERROR: {exc}")
        return 1
    except Exception as exc:
        # Malformed third-party packages should produce a readable launcher
        # error rather than a Python traceback or a silently dead GUI.
        _emit(f"[GEM] ERROR: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
