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
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from tkinter import scrolledtext

if getattr(sys, "frozen", False):
    _SOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    _SOURCE_ROOT = Path(__file__).resolve().parent.parent
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))
import pc_update
from engine import pc_license
from launcher import neo_ui

LAUNCHER_VERSION = pc_update.LAUNCHER_VERSION
LFG_MAGIC = b"GEMLFG\x01"
LFG_KEY = hashlib.sha256(b"GrapeScript-GEM-Engine-LFG-v2-Key").digest()
EXPECTED_LICENSE = b"Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = APP_DIR / "runtime"
STATE_FILE = DATA_DIR / "state.json"
MANIFEST_URL = pc_update.DEFAULT_MANIFEST_URL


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
    # runtime/engine is the canonical updater destination.  Do not let an old
    # release-copy beside it win merely because its filesystem mtime is newer.
    for directory in (DATA_DIR / "engine", APP_DIR):
        candidates = (directory / "GEM.exe", directory / "ruffle.exe")
        installed: list[tuple[float, Path]] = []
        for candidate in candidates:
            try:
                if candidate.is_file() and candidate.stat().st_size > 0:
                    installed.append((candidate.stat().st_mtime, candidate))
            except OSError:
                continue
        if installed:
            return max(installed, key=lambda item: item[0])[1]
    return None


def find_license(search_dirs: list[Path] | None = None) -> Path | None:
    """Return only an authenticated, exact-size License.grp."""
    directories = search_dirs or (APP_DIR, DATA_DIR)
    return pc_license.find_license(directories)


def find_lfg() -> Path | None:
    """Compatibility name: new launches must use License.grp, never LFG.bin."""
    return find_license()


def find_legacy_lfg() -> Path | None:
    """Legacy migration helper; deliberately not used by the launch path."""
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
    try:
        pc_update.extract_zip_safely(archive_path, destination)
    except pc_update.UpdateError as exc:
        raise LauncherError(str(exc)) from exc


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
        return pc_update.extract_w2r_package(package, destination)
    except pc_update.UpdateError as exc:
        raise LauncherError(str(exc)) from exc


def valid_flash_package(package: Path) -> bool:
    return pc_update.valid_flash_package(package)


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
        self.root.geometry("960x650")
        self.root.resizable(False, False)
        self.root.configure(bg=neo_ui.BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._images: list = []

        background = neo_ui.background_image()
        if background is not None:
            self._images.append(background)
            tk.Label(root, image=background, bg=neo_ui.BG, borderwidth=0).place(x=0, y=0)

        logo = neo_ui.photo_from_file(_SOURCE_ROOT / "assets" / "icons" / "gem.png", 68)
        if logo is not None:
            self._images.append(logo)
            tk.Label(root, image=logo, bg=neo_ui.BG, borderwidth=0).place(x=43, y=20)

        def label(text: str, x: int, y: int, size: int = 10, color: str = neo_ui.TEXT, bold: bool = False, anchor: str = "nw"):
            widget = tk.Label(
                root, text=text, font=("Segoe UI", size, "bold" if bold else "normal"),
                fg=color, bg=neo_ui.BG, anchor=anchor, borderwidth=0,
            )
            widget.place(x=x, y=y, anchor=anchor)
            return widget

        label("WHEELY REMASTERED", 122, 25, 18, bold=True)
        label("Neumorphism launcher · GrapeScript© Corporation", 124, 57, 10, neo_ui.MUTED)
        label(f"v{LAUNCHER_VERSION}", 835, 31, 10, neo_ui.MUTED)
        label("GEM ENGINE", 52, 120, 10, neo_ui.MUTED, True)

        self.gem_badge = tk.StringVar(value="GEM: —")
        self.game_badge = tk.StringVar(value="GAME: —")
        self.lic_badge = tk.StringVar(value="LICENSE.GRP: —")
        for variable, x, width in ((self.gem_badge, 52, 190), (self.game_badge, 254, 190), (self.lic_badge, 456, 280)):
            badge = tk.Label(
                root, textvariable=variable, font=("Consolas", 9, "bold"), fg=neo_ui.TEXT,
                bg="#dfe5ee", padx=10, pady=6, anchor="w", relief="flat", borderwidth=0,
            )
            badge.place(x=x, y=148, width=width, height=32)

        label("РЕЖИМ ЗАПУСКА", 52, 199, 9, neo_ui.MUTED, True)
        self.engine_mode = tk.StringVar(value="legacy_swf")
        for value, text, x in (("legacy_swf", "Legacy SWF", 52), ("flash_ultra", "Flash Ultra", 205)):
            tk.Radiobutton(
                root, text=text, value=value, variable=self.engine_mode, indicatoron=False,
                font=("Segoe UI", 9, "bold"), bg=neo_ui.BG, fg=neo_ui.MUTED,
                selectcolor="#d4dce8", activebackground=neo_ui.BG, activeforeground=neo_ui.TEXT,
                relief="flat", borderwidth=0, highlightthickness=0, padx=12, pady=5,
            ).place(x=x, y=222, width=145, height=34)
        label("Обновления устанавливает отдельный stable GEM Updater", 52, 270, 9, neo_ui.MUTED)

        self.status_var = tk.StringVar(value="Инициализация...")
        self.status_label = tk.Label(
            root, textvariable=self.status_var, font=("Segoe UI", 10, "bold"),
            fg=neo_ui.ACCENT, bg=neo_ui.BG, anchor="w", borderwidth=0,
        )
        self.status_label.place(x=52, y=307, width=850, height=28)

        label("ДИАГНОСТИКА", 52, 388, 9, neo_ui.MUTED, True)
        self.log_box = scrolledtext.ScrolledText(
            root, height=7, wrap="word", bg="#f0f3f8", fg=neo_ui.TEXT,
            font=("Consolas", 9), relief="flat", borderwidth=0, state="disabled",
            insertbackground=neo_ui.ACCENT, selectbackground="#d5e2f5", selectforeground=neo_ui.TEXT,
        )
        self.log_box.place(x=52, y=416, width=856, height=132)

        self.auto_launch = tk.BooleanVar(value=True)
        tk.Checkbutton(
            root, text="Автозапуск после проверки", variable=self.auto_launch,
            bg=neo_ui.BG, fg=neo_ui.MUTED, selectcolor=neo_ui.BG,
            activebackground=neo_ui.BG, activeforeground=neo_ui.TEXT,
            font=("Segoe UI", 9), relief="flat", borderwidth=0, highlightthickness=0,
            command=self.save_auto_launch,
        ).place(x=42, y=607, width=260, height=28)
        self.play_btn = neo_ui.neo_button(root, "ИГРАТЬ", self.launch_game, width=180, height=58, accent=True)
        self.play_btn.place(x=405, y=588)
        self.play_btn.configure(state="disabled")
        self.update_btn = neo_ui.neo_button(root, "ОБНОВИТЬ", self.open_updater, width=174, height=58)
        self.update_btn.place(x=602, y=588)
        self.close_btn = neo_ui.neo_button(root, "ЗАКРЫТЬ", self.close, width=142, height=58)
        self.close_btn.place(x=798, y=588)

        self.engine_path: Path | None = None
        self.swf_path: Path | None = None
        self.game_process: subprocess.Popen | None = None
        self.updater_process: subprocess.Popen | None = None
        self.state: dict = {}
        self.license_path: Path | None = None
        self.license_ok = False
        self.update_pending = False
        self.update_check_failed = False
        self.pending_plan: list[dict] = []
        self._closing_for_update = False
        self._bootstrap_lock = threading.Lock()
        self.license_monitor = pc_license.LicenseMonitor(APP_DIR / pc_license.LICENSE_NAME, self._license_changed, interval=3.0)
        self.license_monitor.start()
        threading.Thread(target=self._watch_update_exit, daemon=True).start()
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

    def set_status(self, text: str, color: str = neo_ui.ACCENT) -> None:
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

    def _retarget_license_monitor(self, path: Path | None) -> None:
        desired = path or (APP_DIR / pc_license.LICENSE_NAME)
        if self.license_monitor.path == desired:
            return
        self.license_monitor.stop()
        self.license_monitor = pc_license.LicenseMonitor(desired, self._license_changed, interval=3.0)
        self.license_monitor.start()

    def _terminate_game_process(self) -> None:
        process = self.game_process
        if process is None or process.poll() is not None:
            return
        if os.name == "nt":
            try:
                # GEM.exe is a PyInstaller wrapper around the Rust core.  Kill
                # the whole tree, not only the wrapper, when license enforcement
                # or launcher shutdown requires it.
                result = subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=5,
                    check=False,
                )
                if result.returncode == 0:
                    return
            except (OSError, subprocess.SubprocessError):
                pass
        try:
            process.terminate()
        except OSError:
            pass

    def _license_changed(self, valid: bool) -> None:
        self.license_ok = bool(valid)
        if not valid and self.game_process is not None and self.game_process.poll() is None:
            # A license revocation/tamper during play takes effect immediately;
            # do not leave an unauthorized game process running.
            self._terminate_game_process()

        def update() -> None:
            try:
                self.lic_badge.set("LICENSE.GRP: OK" if valid else "LICENSE.GRP: FAIL")
                if not valid:
                    self.status_var.set("Лицензия повреждена или отсутствует — запуск заблокирован")
                    self.status_label.configure(fg=neo_ui.RED)
                self.refresh_play_state()
            except tk.TclError:
                pass

        try:
            self.root.after(0, update)
        except tk.TclError:
            pass

    def refresh_play_state(self) -> None:
        running = self.game_process is not None and self.game_process.poll() is None
        updating = self.updater_process is not None and self.updater_process.poll() is None
        ready = bool(
            self.license_ok
            and not self.update_pending
            and not self.update_check_failed
            and self.engine_path is not None
            and self.swf_path is not None
            and not running
            and not updating
        )
        try:
            self.play_btn.configure(state="normal" if ready else "disabled")
        except tk.TclError:
            pass

    def close(self) -> None:
        self._closing_for_update = True
        # The continuous monitor belongs to the launcher.  Do not leave an
        # unchecked game/core tree running after the launcher is closed.
        self._terminate_game_process()
        self.license_monitor.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _watch_update_exit(self) -> None:
        """Let the updater replace a running launcher executable safely."""
        exit_file = DATA_DIR / "updater-exit"
        while not self._closing_for_update:
            try:
                if exit_file.exists():
                    self._closing_for_update = True
                    self.license_monitor.stop()
                    self.root.after(0, self.root.destroy)
                    return
            except (OSError, tk.TclError):
                return
            time.sleep(0.25)

    def check_for_updates(self, timeout: float = 15) -> bool:
        """Read the manifest without installing anything in the launcher."""
        try:
            manifest = pc_update.fetch_manifest(MANIFEST_URL, timeout=timeout)
            license_entry = manifest.get("license")
            if not isinstance(license_entry, dict) or not license_entry.get("url"):
                raise pc_update.UpdateError("Manifest has no License.grp update entry")
            state = load_state()
            state.setdefault("launcher_version", LAUNCHER_VERSION)
            plan = pc_update.find_pending_updates(manifest, APP_DIR, DATA_DIR, state)
        except Exception as exc:
            self.update_check_failed = True
            self.pending_plan = []
            self.log(f"[updater] Manifest check failed: {exc}")

            def failed() -> None:
                try:
                    self.status_var.set("Не удалось проверить обновления — запуск заблокирован")
                    self.status_label.configure(fg=neo_ui.RED)
                    self.refresh_play_state()
                except tk.TclError:
                    pass
            try:
                self.root.after(0, failed)
            except tk.TclError:
                pass
            return False

        self.pending_plan = plan
        self.update_pending = bool(plan)
        self.update_check_failed = False
        self.state = state
        names = ", ".join(item["name"] for item in plan) or "none"
        self.log(f"[updater] Pending components: {names}")

        def checked() -> None:
            try:
                self.gem_badge.set(f"GEM: {state.get('engine_version', '0.0.0')}")
                self.game_badge.set(f"GAME: {state.get('game_version', '0.0.0')}")
                if plan:
                    self.status_var.set("Доступно обновление: " + names + " — установите через GEM Updater")
                    self.status_label.configure(fg=neo_ui.ACCENT)
                else:
                    self.status_var.set("Все компоненты актуальны")
                    self.status_label.configure(fg=neo_ui.GREEN)
                self.refresh_play_state()
            except tk.TclError:
                pass
        try:
            self.root.after(0, checked)
        except tk.TclError:
            pass
        return not plan

    def open_updater(self) -> None:
        if self.updater_process is not None and self.updater_process.poll() is None:
            return
        if self.game_process is not None and self.game_process.poll() is None:
            self.set_status("Закройте игру перед установкой обновления", neo_ui.ACCENT)
            return
        frozen_updater = APP_DIR / pc_update.UPDATER_EXE_NAME
        legacy_updater = APP_DIR / pc_update.LEGACY_UPDATER_EXE_NAME
        source_updater = _SOURCE_ROOT / "updater" / "updater.py"
        if frozen_updater.is_file():
            command = [str(frozen_updater)]
        elif legacy_updater.is_file():
            command = [str(legacy_updater)]
        elif source_updater.is_file():
            command = [sys.executable, str(source_updater)]
        else:
            self.set_status("GEM.Updater.exe не найден — обновление недоступно", neo_ui.RED)
            return
        command.extend((
            "--app-dir", str(APP_DIR), "--data-dir", str(DATA_DIR),
            "--launcher-pid", str(os.getpid()),
            "--launcher-exe", str(APP_DIR / pc_update.LAUNCHER_EXE_NAME),
        ))
        self.update_pending = True
        self.refresh_play_state()
        self.set_status("Запуск stable GEM Updater...", neo_ui.ACCENT)
        try:
            process = subprocess.Popen(
                command,
                cwd=str(APP_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}),
            )
            self.updater_process = process
            threading.Thread(target=self._watch_updater, args=(process,), daemon=True).start()
        except OSError as exc:
            self.updater_process = None
            self.log(f"[updater] Cannot start: {exc}")
            self.set_status(f"Не удалось запустить updater: {exc}", neo_ui.RED)

    def _watch_updater(self, process: subprocess.Popen) -> None:
        code = process.wait()

        def finished() -> None:
            try:
                if self.updater_process is process:
                    self.updater_process = None
                if not self._closing_for_update:
                    self.log(f"[updater] Exited with code {code}; checking components")
                    self.refresh_play_state()
                    threading.Thread(target=self.bootstrap, daemon=True).start()
            except tk.TclError:
                pass
        try:
            self.root.after(0, finished)
        except tk.TclError:
            pass

    def _head_check(self, url: str) -> None:
        request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Wheely-Remastered/1.7"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                if response.status != 200:
                    raise UpdateSkipped(f"Asset not ready yet (HTTP {response.status})")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise UpdateSkipped(f"Asset not published yet (404), keeping current version") from exc
            raise

    def download_file(self, url: str, destination: Path, expected_sha256: str = "") -> None:
        """Compatibility wrapper; all downloads use the shared safe implementation."""
        try:
            pc_update.download_file(url, destination, expected_sha256=expected_sha256)
        except pc_update.UpdateSkipped as exc:
            raise UpdateSkipped(str(exc)) from exc
        except pc_update.UpdateError as exc:
            raise LauncherError(str(exc)) from exc

    def fetch_manifest(self) -> dict:
        try:
            return pc_update.fetch_manifest(MANIFEST_URL)
        except pc_update.UpdateError as exc:
            raise LauncherError(str(exc)) from exc

    def update_engine(self, remote: dict, state: dict) -> str:
        raise LauncherError("Engine updates are mandatory through GEM.Updater.exe")

    def update_game(self, remote: dict, state: dict) -> str:
        raise LauncherError("Game updates are mandatory through GEM.Updater.exe")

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
        if not self._bootstrap_lock.acquire(blocking=False):
            return
        try:
            if self._closing_for_update:
                return
            self.log(f"[debug] OS: {platform.system()} {platform.release()} ({platform.machine()})")
            self.log(f"[debug] APP_DIR: {APP_DIR}")
            state = load_state()
            state.setdefault("auto_launch", True)
            state.setdefault("launcher_version", LAUNCHER_VERSION)
            self.state = state
            auto_launch = bool(state["auto_launch"])
            self.root.after(0, lambda value=auto_launch: self.auto_launch.set(value))
            self.set_status("Проверка лицензии и обновлений...", neo_ui.ACCENT)

            self.engine_path = find_engine()
            self.swf_path = self.ensure_game_swf()
            self.license_path = find_license()
            self._retarget_license_monitor(self.license_path)
            self.license_ok = self.license_path is not None and pc_license.verify_license(self.license_path)
            if self.license_path is not None:
                self.log(f"[license] License.grp encrypted/HMAC OK ({self.license_path})")
            else:
                self.log(f"[license] ERROR: valid License.grp missing in {APP_DIR} or {DATA_DIR}")

            # The launcher never installs updates itself.  It only reads the
            # manifest and reports a pending plan to the stable updater.
            self.check_for_updates()

            def finish() -> None:
                try:
                    self.lic_badge.set("LICENSE.GRP: OK" if self.license_ok else "LICENSE.GRP: FAIL")
                    self.gem_badge.set(f"GEM: {self.state.get('engine_version', '0.0.0')}")
                    self.game_badge.set(f"GAME: {self.state.get('game_version', '0.0.0')}")
                    if not self.license_ok:
                        self.status_var.set("Ошибка: License.grp отсутствует или повреждён")
                        self.status_label.configure(fg=neo_ui.RED)
                    elif self.update_pending:
                        names = ", ".join(item["name"] for item in self.pending_plan) or "components"
                        self.status_var.set("Обновление не установлено: " + names)
                        self.status_label.configure(fg=neo_ui.ACCENT)
                    elif self.update_check_failed:
                        self.status_var.set("Проверка обновлений недоступна — запуск заблокирован")
                        self.status_label.configure(fg=neo_ui.RED)
                    elif self.engine_path is None or self.swf_path is None:
                        self.status_var.set("Ошибка: отсутствуют GEM.exe или game.swf")
                        self.status_label.configure(fg=neo_ui.RED)
                    else:
                        self.status_var.set("Готово к запуску · лицензия проверена · обновлений нет")
                        self.status_label.configure(fg=neo_ui.GREEN)
                        self.log(f"[ready] {self.engine_path} -> {self.swf_path}")
                    self.refresh_play_state()
                except tk.TclError:
                    pass
            self.root.after(0, finish)

            ready = bool(
                self.license_ok and not self.update_pending and not self.update_check_failed
                and self.engine_path is not None and self.swf_path is not None
            )
            if ready:
                def maybe_auto_launch() -> None:
                    # Tk variables are read on the GUI thread.  launch_game
                    # repeats all guards immediately before creating GEM.exe.
                    if self.auto_launch.get() and not self._closing_for_update:
                        self.launch_game()
                self.root.after(500, maybe_auto_launch)
        except Exception as exc:
            self.log(f"[error] Initialization failed: {exc}")
            self.set_status(f"Ошибка инициализации: {exc}", neo_ui.RED)
            try:
                self.root.after(0, self.refresh_play_state)
            except tk.TclError:
                pass
        finally:
            self._bootstrap_lock.release()

    def save_auto_launch(self) -> None:
        # Merge with the latest on-disk state so an updater's component hashes
        # cannot be overwritten by a stale in-memory launcher state.
        state = load_state()
        state["auto_launch"] = self.auto_launch.get()
        self.state = state
        try:
            save_state(state)
        except OSError as exc:
            self.log(f"[error] Cannot save auto-launch preference: {exc}")
            self.set_status("Ошибка сохранения настройки автозапуска", neo_ui.RED)

    def launch_game(self) -> bool:
        # These guards are intentionally repeated at the process-creation
        # boundary, not only in the background bootstrap thread.
        if self.update_pending or self.update_check_failed:
            self.log("[launch] BLOCKED: an update is pending or its manifest could not be checked")
            self.set_status("Сначала установите обновление через GEM Updater", neo_ui.ACCENT)
            self.refresh_play_state()
            return False
        if self.updater_process is not None and self.updater_process.poll() is None:
            self.set_status("Идёт установка обновления — запуск заблокирован", neo_ui.ACCENT)
            return False
        # Re-read the remote manifest at the actual launch boundary.  A cached
        # "no updates" result from window opening is not sufficient.
        if not self.check_for_updates(timeout=8):
            self.set_status("Обновление доступно или проверка недоступна — запуск заблокирован", neo_ui.ACCENT)
            return False
        if not self.license_ok or self.license_path is None or not pc_license.verify_license(self.license_path):
            self.license_ok = False
            self.log("[launch] BLOCKED: License.grp failed final verification")
            self._license_changed(False)
            return False
        if self.game_process is not None and self.game_process.poll() is None:
            self.log("[launch] Game is already running")
            return False
        if not self.engine_path or not self.swf_path:
            self.set_status("Ошибка: файлы игры ещё не готовы", neo_ui.RED)
            return False
        mode = self.engine_mode.get()
        target = self.swf_path
        command = [str(self.engine_path), str(target)]
        if mode == "flash_ultra":
            try:
                target = self.ensure_flash_package()
            except (OSError, zipfile.BadZipFile, LauncherError) as exc:
                self.log(f"[error] Cannot create Flash container: {exc}")
                self.set_status("Ошибка создания Flash Ultra контейнера", neo_ui.RED)
                return False
            if target is None:
                self.set_status("Ошибка: нет game.swf для Flash Ultra", neo_ui.RED)
                return False
            command = [str(self.engine_path), str(target), "--mode", "flash_ultra"]
        self.log(f"[launch] mode={mode} | exec: {self.engine_path.name} {target.name}")
        try:
            process = subprocess.Popen(
                command,
                cwd=str(APP_DIR),
                stdin=subprocess.DEVNULL,
                # A PIPE is important: the Rust core sees redirected stdout and
                # does not attach itself to the parent console.
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}),
            )
            self.game_process = process
            self.play_btn.configure(state="disabled")
            threading.Thread(target=self._read_game_output, args=(process,), daemon=True).start()
            threading.Thread(target=self._watch_game, args=(process,), daemon=True).start()
            return True
        except Exception as exc:
            self.game_process = None
            self.log(f"[error] Launch failed: {exc}")
            self.set_status("Ошибка запуска!", neo_ui.RED)
            self.refresh_play_state()
            return False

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
                self.refresh_play_state()
                if not self.license_ok:
                    self.status_var.set("Лицензия недействительна — запуск заблокирован")
                    self.status_label.configure(fg=neo_ui.RED)
                elif self.update_pending or self.update_check_failed:
                    self.status_var.set("Запуск заблокирован до установки обновлений")
                    self.status_label.configure(fg=neo_ui.ACCENT)
                elif code == 0:
                    self.set_status("Игра закрыта. Готово к запуску", neo_ui.GREEN)
                else:
                    self.log(f"[error] GEM exited with code {code}; see the log above")
                    self.set_status(f"GEM завершился с ошибкой (код {code})", neo_ui.RED)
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
