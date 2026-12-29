#!/usr/bin/env python3
"""Wheely Remastered PC launcher with safe updates and persistent diagnostics."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from tkinter import scrolledtext

LAUNCHER_VERSION = "1.6.0"
LFG_MAGIC = b"GEMLFG\x01"
LFG_KEY = hashlib.sha256(b"GrapeScript-GEM-Engine-LFG-v2-Key").digest()
EXPECTED_LICENSE = b"Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = APP_DIR / "runtime"
STATE_FILE = DATA_DIR / "state.json"
MANIFEST_URL = (
    "https://raw.githubusercontent.com/GrapeGG-developer/wheely2-remaster/main/updater/manifest.json"
)


class LauncherError(Exception):
    pass


class UpdateSkipped(LauncherError):
    """The remote asset has not been published yet; keep the current install."""


def _xor_stream(data: bytes, key: bytes) -> bytes:
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def verify_lfg_blob(blob: bytes) -> bool:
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


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            return state
    except (OSError, ValueError, TypeError):
        pass
    return {"engine_version": "0.0.0", "game_version": "0.0.0", "auto_launch": True}


def save_state(state: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=STATE_FILE.name + ".", suffix=".tmp", dir=DATA_DIR)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(state, stream, indent=2)
        os.replace(temporary, STATE_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def version_key(value: object) -> tuple[int, ...]:
    numbers = tuple(int(part) for part in re.findall(r"\d+", str(value)))
    return numbers or (0,)


def is_newer(remote: object, current: object) -> bool:
    return version_key(remote) > version_key(current)


def find_engine() -> Path | None:
    candidates = (
        DATA_DIR / "engine" / "GEM.exe",
        APP_DIR / "GEM.exe",
        DATA_DIR / "engine" / "ruffle.exe",
        APP_DIR / "ruffle.exe",
    )
    installed: list[tuple[float, Path]] = []
    for candidate in candidates:
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                installed.append((candidate.stat().st_mtime, candidate))
        except OSError:
            continue
    if not installed:
        return None
    # An updater may leave an older GEM.exe beside the new runtime/engine copy.
    return max(installed, key=lambda item: item[0])[1]


def find_lfg() -> Path | None:
    for candidate in (APP_DIR / "LFG.bin", DATA_DIR / "LFG.bin"):
        try:
            if candidate.is_file() and verify_lfg_blob(candidate.read_bytes()):
                return candidate
        except OSError:
            continue
    return None


def valid_swf(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            header = stream.read(8)
        return len(header) == 8 and header[:3] in (b"FWS", b"CWS", b"ZWS")
    except OSError:
        return False


def _archive_path(info: zipfile.ZipInfo) -> PurePosixPath:
    name = info.filename.replace("\\", "/")
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts:
        raise LauncherError(f"Unsafe path in package: {info.filename!r}")
    if path.parts and (":" in path.parts[0] or not path.parts[0]):
        raise LauncherError(f"Unsafe path in package: {info.filename!r}")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise LauncherError(f"Symbolic links are not allowed: {info.filename!r}")
    return path


def extract_zip_safely(archive_path: Path, destination: Path) -> None:
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent))
    backup: Path | None = None
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            for info in archive.infolist():
                relative = _archive_path(info)
                target = temporary.resolve().joinpath(*relative.parts).resolve()
                if target != temporary.resolve() and temporary.resolve() not in target.parents:
                    raise LauncherError(f"Package entry escapes destination: {info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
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
    except (zipfile.BadZipFile, OSError) as exc:
        shutil.rmtree(temporary, ignore_errors=True)
        raise LauncherError(f"Cannot unpack {archive_path.name}: {exc}") from exc
    except Exception as exc:
        shutil.rmtree(temporary, ignore_errors=True)
        if isinstance(exc, LauncherError):
            raise
        raise LauncherError(f"Cannot unpack {archive_path.name}: {exc}") from exc


def _package_manifest(archive: zipfile.ZipFile, name: str = "manifest.json") -> dict:
    try:
        value = json.loads(archive.read(name).decode("utf-8"))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LauncherError(f"Invalid {name} in package") from exc
    if not isinstance(value, dict):
        raise LauncherError(f"Invalid {name} in package")
    return value


def _verify_package_entry(archive: zipfile.ZipFile, manifest: dict, entry: str) -> None:
    path = PurePosixPath(entry)
    if not entry or path.is_absolute() or ".." in path.parts:
        raise LauncherError(f"Invalid package entry: {entry!r}")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise LauncherError("Package manifest has no valid files table")
    metadata = files.get(entry)
    if not isinstance(metadata, dict):
        raise LauncherError(f"Package does not describe {entry}")
    try:
        data = archive.read(entry)
    except KeyError as exc:
        raise LauncherError(f"Package entry is missing: {entry}") from exc
    if "size" in metadata and len(data) != metadata["size"]:
        raise LauncherError(f"Size mismatch for {entry}")
    expected = metadata.get("sha256")
    if expected and not hmac.compare_digest(hashlib.sha256(data).hexdigest(), str(expected).lower()):
        raise LauncherError(f"SHA-256 mismatch for {entry}")


def extract_w2r_package(package: Path, destination: Path) -> Path:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _package_manifest(archive)
            if manifest.get("format") != "w2r":
                raise LauncherError("Not a W2R package")
            entry = manifest.get("entry", "game/game.swf")
            if not isinstance(entry, str):
                raise LauncherError("Invalid W2R entry")
            _verify_package_entry(archive, manifest, entry)
    except zipfile.BadZipFile as exc:
        raise LauncherError(f"Damaged W2R package: {package.name}") from exc
    extract_zip_safely(package, destination)
    return destination.joinpath(*PurePosixPath(entry).parts)


def valid_flash_package(package: Path) -> bool:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _package_manifest(archive, "gem.json")
            if manifest.get("format") != "flash":
                return False
            entry = manifest.get("entry", "core/game.swf")
            if not isinstance(entry, str):
                return False
            _verify_package_entry(archive, manifest, entry)
            return archive.read(entry)[:3] in (b"FWS", b"CWS", b"ZWS")
    except (OSError, zipfile.BadZipFile, LauncherError):
        return False


def package_version(package: Path) -> tuple[int, ...]:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _package_manifest(archive)
            return version_key(manifest.get("version", "0"))
    except (OSError, zipfile.BadZipFile, LauncherError):
        return (0,)


class LauncherApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"Wheely Remastered · v{LAUNCHER_VERSION}")
        self.root.geometry("660x440")
        self.root.resizable(False, False)
        self.root.configure(bg="#0a0f1c")

        header = tk.Frame(root, bg="#111827", padx=20, pady=14)
        header.pack(fill="x")
        title_row = tk.Frame(header, bg="#111827")
        title_row.pack(fill="x")
        tk.Label(title_row, text="WHEELY REMASTERED", font=("Segoe UI", 14, "bold"), fg="#f8fafc", bg="#111827").pack(side="left")
        tk.Label(title_row, text=f"Launcher v{LAUNCHER_VERSION}", font=("Consolas", 9), fg="#64748b", bg="#111827").pack(side="right")

        badges = tk.Frame(header, bg="#111827", pady=6)
        badges.pack(fill="x")
        self.gem_badge = tk.StringVar(value="GEM: —")
        self.game_badge = tk.StringVar(value="GAME: —")
        self.lic_badge = tk.StringVar(value="LFG v2: —")
        for variable, color in ((self.gem_badge, "#38bdf8"), (self.game_badge, "#a78bfa"), (self.lic_badge, "#4ade80")):
            tk.Label(badges, textvariable=variable, font=("Consolas", 9, "bold"), fg=color, bg="#1e293b", padx=8, pady=3).pack(side="left", padx=(0, 8))

        self.engine_mode = tk.StringVar(value="legacy_swf")
        mode_frame = tk.Frame(badges, bg="#111827")
        mode_frame.pack(side="right")
        for value, text in (("legacy_swf", "Legacy SWF"), ("flash_ultra", "Flash Ultra")):
            tk.Radiobutton(mode_frame, text=text, value=value, variable=self.engine_mode, indicatoron=False, font=("Segoe UI", 8, "bold"), bg="#1e293b", fg="#94a3b8", selectcolor="#0284c7", activebackground="#334155", activeforeground="#f8fafc", relief="flat", padx=10, pady=3).pack(side="left", padx=(4, 0))

        self.status_var = tk.StringVar(value="Инициализация...")
        self.status_label = tk.Label(root, textvariable=self.status_var, font=("Segoe UI", 10, "bold"), fg="#38bdf8", bg="#0a0f1c", anchor="w")
        self.status_label.pack(fill="x", padx=20, pady=(12, 4))

        self.log_box = scrolledtext.ScrolledText(root, height=14, bg="#060911", fg="#cbd5e1", font=("Consolas", 9), relief="flat", state="disabled", insertbackground="#38bdf8")
        self.log_box.pack(fill="both", expand=True, padx=20, pady=4)

        footer = tk.Frame(root, bg="#0a0f1c", padx=20, pady=12)
        footer.pack(fill="x")
        self.auto_launch = tk.BooleanVar(value=True)
        tk.Checkbutton(footer, text="Автозапуск после проверки", variable=self.auto_launch, bg="#0a0f1c", fg="#94a3b8", selectcolor="#1e293b", activebackground="#0a0f1c", activeforeground="#f8fafc", font=("Segoe UI", 9), command=self.save_auto_launch).pack(side="left")
        tk.Button(footer, text="Закрыть", font=("Segoe UI", 9), bg="#1e293b", fg="#f8fafc", relief="flat", padx=16, pady=6, command=self.root.destroy).pack(side="right", padx=(8, 0))
        self.play_btn = tk.Button(footer, text="ИГРАТЬ", font=("Segoe UI", 9, "bold"), bg="#22c55e", fg="#052e16", activebackground="#16a34a", relief="flat", padx=24, pady=6, state="disabled", command=self.launch_game)
        self.play_btn.pack(side="right")

        self.engine_path: Path | None = None
        self.swf_path: Path | None = None
        self.game_process: subprocess.Popen | None = None
        self.state: dict = {}
        threading.Thread(target=self.bootstrap, daemon=True).start()

    def log(self, text: str) -> None:
        def append() -> None:
            try:
                self.log_box.configure(state="normal")
                self.log_box.insert("end", text + "\n")
                self.log_box.see("end")
                self.log_box.configure(state="disabled")
            except tk.TclError:
                pass
        try:
            self.root.after(0, append)
        except tk.TclError:
            pass

    def set_status(self, text: str, color: str = "#38bdf8") -> None:
        def update() -> None:
            try:
                self.status_var.set(text)
                self.status_label.configure(fg=color)
            except tk.TclError:
                pass
        try:
            self.root.after(0, update)
        except tk.TclError:
            pass

    def _head_check(self, url: str) -> None:
        request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Wheely-Remastered/1.6"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                if response.status != 200:
                    raise UpdateSkipped(f"Asset not ready yet (HTTP {response.status})")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise UpdateSkipped(f"Asset not published yet (404), keeping current version") from exc
            raise

    def download_file(self, url: str, destination: Path, expected_sha256: str = "") -> None:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https":
            raise LauncherError("Updates require an HTTPS URL")
        if expected_sha256 and not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
            raise LauncherError("Invalid SHA-256 in update manifest")
        self.log(f"[updater] GET {url}")
        self._head_check(url)
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".part", dir=destination.parent)
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Wheely-Remastered/1.6"})
            with urllib.request.urlopen(request, timeout=30) as response, temporary.open("wb") as output:
                shutil.copyfileobj(response, output, length=1024 * 1024)
            if temporary.stat().st_size == 0:
                raise LauncherError("Downloaded file is empty")
            digest = sha256_file(temporary)
            self.log(f"[updater] Downloaded {destination.name} ({temporary.stat().st_size / 1024 / 1024:.2f} MB) sha256={digest[:12]}…")
            if expected_sha256 and not hmac.compare_digest(digest.lower(), expected_sha256.lower()):
                raise LauncherError(f"SHA-256 mismatch: {digest[:12]} != {expected_sha256[:12]}")
            os.replace(temporary, destination)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise UpdateSkipped("Asset disappeared during download; keeping current version") from exc
            raise
        finally:
            temporary.unlink(missing_ok=True)

    def fetch_manifest(self) -> dict:
        request = urllib.request.Request(MANIFEST_URL, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(request, timeout=10) as response:
            manifest = json.loads(response.read().decode("utf-8"))
        if not isinstance(manifest, dict):
            raise LauncherError("Invalid update manifest")
        return manifest

    def update_engine(self, remote: dict, state: dict) -> str:
        version = str(remote.get("version", ""))
        url = remote.get("url")
        current = str(state.get("engine_version", "0.0.0"))
        if not version or not isinstance(url, str) or not url:
            return current
        if not is_newer(version, current) and find_engine() is not None:
            return current
        engine_dir = DATA_DIR / "engine"
        engine_dir.mkdir(parents=True, exist_ok=True)
        if url.lower().endswith(".exe"):
            self.download_file(url, engine_dir / "GEM.exe", str(remote.get("sha256") or ""))
        else:
            archive = DATA_DIR / "downloads" / f"engine-{version}.zip"
            self.download_file(url, archive, str(remote.get("sha256") or ""))
            extract_zip_safely(archive, engine_dir)
            nested = sorted(engine_dir.rglob("GEM.exe")) + sorted(engine_dir.rglob("ruffle.exe"))
            if nested and nested[0].parent != engine_dir:
                shutil.copy2(nested[0], engine_dir / nested[0].name)
        installed = [engine_dir / "GEM.exe", engine_dir / "ruffle.exe"]
        installed.extend(engine_dir.rglob("GEM.exe"))
        installed.extend(engine_dir.rglob("ruffle.exe"))
        if not any(candidate.is_file() and candidate.stat().st_size > 0 for candidate in installed):
            raise LauncherError("Downloaded engine does not contain GEM.exe")
        state["engine_version"] = version
        save_state(state)
        self.log(f"[updater] GEM updated: {current} -> {version}")
        return version

    def update_game(self, remote: dict, state: dict) -> str:
        version = str(remote.get("version", ""))
        url = remote.get("url")
        current = str(state.get("game_version", "0.0.0"))
        if not version or not isinstance(url, str) or not url:
            return current
        if not is_newer(version, current) and valid_swf(DATA_DIR / "game" / "game" / "game.swf"):
            return current
        if url.lower().endswith(".w2r"):
            package = DATA_DIR / "downloads" / f"game-{version}.w2r"
            self.download_file(url, package, str(remote.get("sha256") or ""))
            extracted = extract_w2r_package(package, DATA_DIR / "game")
            if not valid_swf(extracted):
                raise LauncherError("Downloaded W2R entry is not a valid SWF")
        elif url.lower().endswith(".swf"):
            target = DATA_DIR / "game" / "game" / "game.swf"
            self.download_file(url, target, str(remote.get("sha256") or ""))
            if not valid_swf(target):
                raise LauncherError("Downloaded game is not a valid SWF")
        else:
            raise LauncherError("Unsupported game package URL")
        state["game_version"] = version
        save_state(state)
        self.log(f"[updater] Game updated: {current} -> {version}")
        return version

    def ensure_game_swf(self) -> Path | None:
        current = DATA_DIR / "game" / "game" / "game.swf"
        if valid_swf(current):
            return current
        packages = list(APP_DIR.glob("*.w2r")) + list((DATA_DIR / "downloads").glob("*.w2r"))
        for package in sorted(packages, key=package_version, reverse=True):
            try:
                self.log(f"[game] Unpacking local package: {package.name}")
                extracted = extract_w2r_package(package, DATA_DIR / "game")
                if valid_swf(extracted):
                    return extracted
            except (LauncherError, OSError) as exc:
                self.log(f"[game] Skipped invalid package {package.name}: {exc}")
        for candidate in (APP_DIR / "game.swf", APP_DIR / "wheely-21.swf"):
            if valid_swf(candidate):
                return candidate
        return None

    def ensure_flash_package(self) -> Path | None:
        for candidate in (DATA_DIR / "game" / "wheely2.flash", APP_DIR / "wheely2.flash", DATA_DIR / "downloads" / "game.flash"):
            if valid_flash_package(candidate):
                return candidate
        swf = self.swf_path
        if swf is None or not valid_swf(swf):
            return None
        # Build a real GEM container locally when no downloadable Flash package
        # is installed.  Keep native 35 FPS timing; 60 FPS is only a render hint.
        target = DATA_DIR / "game" / "wheely2.flash"
        target.parent.mkdir(parents=True, exist_ok=True)
        swf_data = swf.read_bytes()
        manifest = {
            "format": "flash",
            "format_version": 1,
            "engine": "GEM Engine",
            "vendor": "GrapeScript© Corporation",
            "id": "wheely2-remaster",
            "title": "Wheely 2 Remastered",
            "version": "0.2.0",
            "entry": "core/game.swf",
            "compat_mode": "flash_ultra",
            "display": {"width": 640, "height": 480, "fps": 35, "render_target_fps": 60, "scale_mode": "show_all", "backend": "auto"},
            "mods_enabled": False,
            "debug_panel": True,
            "files": {"core/game.swf": {"size": len(swf_data), "sha256": hashlib.sha256(swf_data).hexdigest()}},
        }
        temporary = target.with_suffix(".tmp")
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("gem.json", json.dumps(manifest, indent=2, ensure_ascii=False))
            archive.writestr("core/game.swf", swf_data)
        os.replace(temporary, target)
        return target

    def bootstrap(self) -> None:
        try:
            self.log(f"[debug] OS: {platform.system()} {platform.release()} ({platform.machine()})")
            self.log(f"[debug] APP_DIR: {APP_DIR}")
            state = load_state()
            state.setdefault("auto_launch", True)
            self.state = state
            auto_launch = bool(state["auto_launch"])
            engine_current = str(state.get("engine_version", "0.0.0"))
            game_current = str(state.get("game_version", "0.0.0"))
            self.root.after(0, lambda value=auto_launch: self.auto_launch.set(value))
            self.root.after(0, lambda: (self.gem_badge.set(f"GEM: {engine_current}"), self.game_badge.set(f"GAME: {game_current}")))

            try:
                self.set_status("Проверка обновлений...")
                manifest = self.fetch_manifest()
                for component, updater in (("engine", self.update_engine), ("game", self.update_game)):
                    try:
                        remote = manifest.get(component, {})
                        if not isinstance(remote, dict):
                            raise LauncherError(f"Invalid {component} update entry")
                        updated = updater(remote, state)
                        if component == "engine":
                            engine_current = updated
                        else:
                            game_current = updated
                    except UpdateSkipped as exc:
                        self.log(f"[updater] {component}: {exc}")
                    except Exception as exc:
                        # A failed optional update must not prevent the existing
                        # installation from starting.
                        self.log(f"[updater] {component} update skipped: {exc}")
                self.root.after(0, lambda: (self.gem_badge.set(f"GEM: {engine_current}"), self.game_badge.set(f"GAME: {game_current}")))
            except Exception as exc:
                self.log(f"[updater] Offline / manifest unavailable: {exc}")

            license_path = find_lfg()
            if license_path is None:
                self.root.after(0, lambda: self.lic_badge.set("LFG v2: FAIL"))
                self.log(f"[license] ERROR: valid encrypted LFG.bin v2 missing in {APP_DIR}")
                self.set_status("Ошибка: не найден или повреждён LFG.bin v2", "#f87171")
                return
            self.root.after(0, lambda: self.lic_badge.set("LFG v2: OK"))
            self.log(f"[license] HMAC-SHA256 OK ({license_path})")

            self.engine_path = find_engine()
            self.swf_path = self.ensure_game_swf()
            if self.engine_path is None or self.swf_path is None:
                self.log(f"[error] GEM={self.engine_path or 'missing'} | SWF={self.swf_path or 'missing'}")
                self.set_status("Ошибка: отсутствуют файлы GEM.exe или game.swf", "#f87171")
                return
            self.set_status(f"Готово к запуску (GEM {engine_current} · Game {game_current})", "#4ade80")
            self.log(f"[ready] {self.engine_path} -> {self.swf_path}")
            self.root.after(0, lambda: self.play_btn.configure(state="normal"))

            def maybe_auto_launch() -> None:
                # Tk variables must be read on the GUI thread, not bootstrap's
                # worker thread.
                if self.auto_launch.get():
                    self.launch_game()

            self.root.after(500, maybe_auto_launch)
        except Exception as exc:
            # Never leave the GUI stuck on 'Initialization...' after a corrupt
            # state file, permission error, or malformed local package.
            self.log(f"[error] Initialization failed: {exc}")
            self.set_status(f"Ошибка инициализации: {exc}", "#f87171")

    def save_auto_launch(self) -> None:
        state = self.state if self.state else load_state()
        state["auto_launch"] = self.auto_launch.get()
        self.state = state
        try:
            save_state(state)
        except OSError as exc:
            self.log(f"[error] Cannot save auto-launch preference: {exc}")
            self.set_status("Ошибка сохранения настройки автозапуска", "#f87171")

    def launch_game(self) -> None:
        if self.game_process is not None and self.game_process.poll() is None:
            self.log("[launch] Game is already running")
            return
        if not self.engine_path or not self.swf_path:
            self.set_status("Ошибка: файлы игры ещё не готовы", "#f87171")
            return
        mode = self.engine_mode.get()
        target = self.swf_path
        command = [str(self.engine_path), str(target)]
        if mode == "flash_ultra":
            try:
                target = self.ensure_flash_package()
            except (OSError, zipfile.BadZipFile, LauncherError) as exc:
                self.log(f"[error] Cannot create Flash container: {exc}")
                self.set_status("Ошибка создания Flash Ultra контейнера", "#f87171")
                return
            if target is None:
                self.set_status("Ошибка: нет game.swf для Flash Ultra", "#f87171")
                return
            command = [str(self.engine_path), str(target), "--mode", "flash_ultra"]
        self.log(f"[launch] mode={mode} | exec: {self.engine_path.name} {target.name}")
        try:
            process = subprocess.Popen(
                command,
                cwd=str(APP_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            )
            self.game_process = process
            self.play_btn.configure(state="disabled")
            threading.Thread(target=self._read_game_output, args=(process,), daemon=True).start()
            threading.Thread(target=self._watch_game, args=(process,), daemon=True).start()
        except Exception as exc:
            self.game_process = None
            self.log(f"[error] Launch failed: {exc}")
            self.set_status("Ошибка запуска!", "#f87171")
            self.play_btn.configure(state="normal")

    def _read_game_output(self, process: subprocess.Popen) -> None:
        if process.stdout is None:
            return
        try:
            for line in process.stdout:
                self.log(f"[gem] {line.rstrip()}")
        except (OSError, ValueError):
            pass
        finally:
            process.stdout.close()

    def _watch_game(self, process: subprocess.Popen) -> None:
        code = process.wait()
        def finished() -> None:
            try:
                if self.game_process is process:
                    self.game_process = None
                self.play_btn.configure(state="normal")
                if code == 0:
                    self.set_status("Игра закрыта. Готово к запуску", "#4ade80")
                else:
                    self.log(f"[error] GEM exited with code {code}; see the log above")
                    self.set_status(f"GEM завершился с ошибкой (код {code})", "#f87171")
            except tk.TclError:
                pass
        try:
            self.root.after(0, finished)
        except tk.TclError:
            pass


def main() -> None:
    root = tk.Tk()
    LauncherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
