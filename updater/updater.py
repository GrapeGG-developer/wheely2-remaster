#!/usr/bin/env python3
"""Stable GEM Updater for Wheely Remastered.

This program is intentionally not part of its own update plan.  It updates the
launcher, engine, game, License.grp, and any additional manifest components,
while leaving GEM.Updater.exe untouched.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path

if getattr(sys, "frozen", False):
    _SOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    _SOURCE_ROOT = Path(__file__).resolve().parents[1]
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

import pc_update
from engine import pc_license

try:
    import tkinter as tk
    from tkinter import scrolledtext, ttk
except ImportError:  # Headless update checks remain usable without Tk.
    tk = None
    scrolledtext = None
    ttk = None


if getattr(sys, "frozen", False):
    DEFAULT_APP_DIR = Path(sys.executable).resolve().parent
else:
    DEFAULT_APP_DIR = _SOURCE_ROOT


def windows_no_console_kwargs() -> dict:
    if os.name != "nt":
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_uint32()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Existing but inaccessible processes must not be treated as safely
        # replaceable executables.
        return True
    except OSError:
        return False


class UpdateManager:
    def __init__(
        self,
        app_dir: Path | None = None,
        data_dir: Path | None = None,
        manifest_url: str = pc_update.DEFAULT_MANIFEST_URL,
        logger=None,
        launcher_pid: int = 0,
        launcher_exe: Path | None = None,
        restart_launcher: bool = True,
    ) -> None:
        self.app_dir = Path(app_dir or DEFAULT_APP_DIR).resolve()
        self.data_dir = Path(data_dir or (self.app_dir / "runtime")).resolve()
        self.manifest_url = manifest_url
        self.logger = logger or self._file_logger
        self.launcher_pid = int(launcher_pid or 0)
        self.launcher_exe = Path(launcher_exe).resolve() if launcher_exe else self.app_dir / pc_update.LAUNCHER_EXE_NAME
        self.restart_launcher = restart_launcher
        self.staging = self.data_dir / "updates"
        self.exit_file = self.data_dir / "updater-exit"
        self.own_executable = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else Path(__file__).resolve()
        self.state = pc_update.load_state(self.data_dir)
        self.state.setdefault("launcher_version", pc_update.LAUNCHER_VERSION)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.staging.mkdir(parents=True, exist_ok=True)

    def _file_logger(self, message: str) -> None:
        try:
            with (self.data_dir / "updater.log").open("a", encoding="utf-8") as stream:
                stream.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
        except OSError:
            pass

    def log(self, message: str) -> None:
        try:
            self.logger(message)
        except Exception:
            self._file_logger(message)

    def fetch(self) -> dict:
        return pc_update.fetch_manifest(self.manifest_url)

    def plan(self, manifest: dict) -> list[dict]:
        return pc_update.find_pending_updates(manifest, self.app_dir, self.data_dir, self.state)

    def _stage_name(self, name: str, entry: dict) -> Path:
        suffix = Path(urllib.parse.urlparse(str(entry.get("url", ""))).path).suffix
        if not suffix:
            suffix = ".bin"
        safe = "".join(character if character.isalnum() or character in "-_." else "_" for character in name)
        return self.staging / f"{safe}{suffix}"

    def _download_and_validate(self, item: dict) -> Path:
        name = item["name"]
        entry = item["entry"]
        expected_hash = entry.get("sha256")
        if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_hash):
            raise pc_update.UpdateError(f"Missing or invalid SHA-256 for {name}")
        stage = self._stage_name(name, entry)
        self.log(f"Downloading {name} {entry.get('version', '')}")
        pc_update.download_file(
            str(entry["url"]),
            stage,
            expected_sha256=str(entry.get("sha256", "")),
            expected_size=entry.get("size") if isinstance(entry.get("size"), int) else None,
        )
        kind = item["kind"]
        if name == "license":
            expected_size = entry.get("size") if isinstance(entry.get("size"), int) else pc_license.LICENSE_SIZE
            if not pc_license.verify_license(stage, expected_size=expected_size):
                raise pc_update.UpdateError("Downloaded License.grp failed authentication")
        elif kind == "game-package":
            # Validate before touching the installed game.
            pc_update.extract_w2r_package(stage, self.staging / f"{name}-package")
        elif name == "game" and str(stage).lower().endswith(".swf"):
            if not pc_update.valid_swf(stage):
                raise pc_update.UpdateError("Downloaded game is not a valid SWF")
        elif kind == "engine-package":
            with zipfile.ZipFile(stage) as archive:
                names = [info.filename for info in archive.infolist() if not info.is_dir()]
            if not any(name.endswith("/GEM.exe") or name == "GEM.exe" or name.endswith("/ruffle.exe") or name == "ruffle.exe" for name in names):
                raise pc_update.UpdateError("Engine package does not contain GEM.exe")
        return stage

    def _assert_not_self(self, target: Path) -> None:
        try:
            resolved = target.resolve()
        except OSError:
            resolved = target.absolute()
        if resolved == self.own_executable or resolved.name.lower() in pc_update.UPDATER_NAMES:
            raise pc_update.UpdateError("Refusing to update the stable updater itself")
        allowed_roots = (self.app_dir.resolve(), self.data_dir.resolve())
        if not any(resolved == root or root in resolved.parents for root in allowed_roots):
            raise pc_update.UpdateError("Update target escapes the installation directory")

    def _install_file(self, stage: Path, target: Path) -> None:
        self._assert_not_self(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        # os.replace is atomic on the same filesystem.  A backup makes a failed
        # Windows replacement recoverable without leaving a half-written file.
        backup = target.with_name(f".{target.name}.backup-{os.getpid()}")
        try:
            if target.exists():
                if backup.exists():
                    backup.unlink()
                target.replace(backup)
            os.replace(stage, target)
            if backup.exists():
                backup.unlink()
        except Exception:
            if backup.exists() and not target.exists():
                backup.replace(target)
            raise

    def _install_package(self, stage: Path, item: dict) -> None:
        target = item["target"]
        self._assert_not_self(target)
        kind = item["kind"]
        name = item["name"]
        if kind in ("engine-package", "game-package"):
            if kind == "game-package":
                pc_update.extract_w2r_package(stage, target)
            else:
                pc_update.extract_zip_safely(stage, target)
                candidates = list(target.rglob("GEM.exe")) + list(target.rglob("ruffle.exe"))
                if not candidates:
                    raise pc_update.UpdateError("Installed engine package has no GEM.exe")
                # Keep a canonical top-level executable for the launcher.
                canonical = target / candidates[0].name
                if candidates[0] != canonical:
                    import shutil
                    shutil.copy2(candidates[0], canonical)
        else:
            self._install_file(stage, target)
        self.log(f"Installed {name}")

    def _wait_for_launcher_exit(self) -> None:
        if not self.launcher_pid or not process_exists(self.launcher_pid):
            return
        self.exit_file.parent.mkdir(parents=True, exist_ok=True)
        self.exit_file.write_text(str(os.getpid()), encoding="ascii")
        self.log("Waiting for Wheely Remastered to close for its update")
        deadline = time.monotonic() + 60
        while process_exists(self.launcher_pid):
            if time.monotonic() >= deadline:
                self.exit_file.unlink(missing_ok=True)
                raise pc_update.UpdateError("Timed out waiting for the launcher to close")
            time.sleep(0.25)
        self.exit_file.unlink(missing_ok=True)
        # PyInstaller onefile has a short-lived bootloader parent as well as
        # the Python child.  Give the image handle time to be released.
        time.sleep(1.0)

    def _restart_launcher(self) -> None:
        if not self.restart_launcher or not self.launcher_exe.is_file():
            return
        import subprocess

        self.log(f"Starting updated launcher: {self.launcher_exe}")
        subprocess.Popen(
            [str(self.launcher_exe)],
            cwd=str(self.app_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **windows_no_console_kwargs(),
        )

    def _install_launcher(self, stage: Path) -> None:
        target = self.launcher_exe
        self._assert_not_self(target)
        # A running Windows executable cannot be replaced.  Ask the launcher to
        # close, wait for it, then atomically install and restart the new one.
        self._wait_for_launcher_exit()
        for attempt in range(20):
            try:
                self._install_file(stage, target)
                break
            except OSError:
                if attempt == 19:
                    raise
                time.sleep(0.5)

    def run(self, check_only: bool = False) -> list[dict]:
        self.log(f"GEM Updater {pc_update.UPDATER_VERSION} stable; self-update disabled")
        manifest = self.fetch()
        license_entry = manifest.get("license")
        if not isinstance(license_entry, dict) or not license_entry.get("url"):
            raise pc_update.UpdateError("Manifest has no License.grp update entry")
        plan = self.plan(manifest)
        if check_only:
            self.log("Pending components: " + (", ".join(item["name"] for item in plan) or "none"))
            return plan
        if not plan:
            self.log("All components are up to date")
            return []

        # Download and authenticate everything before replacing any component.
        staged: list[tuple[dict, Path]] = []
        for item in plan:
            staged.append((item, self._download_and_validate(item)))

        launcher_item = next((item for item, _ in staged if item["name"] == "launcher"), None)
        for item, stage in staged:
            if item["name"] == "launcher":
                continue
            self._install_package(stage, item)
            payload_hash = None
            if item["name"] == "game" and item["kind"] == "game-package":
                payload_hash = pc_update.sha256_file(pc_update.data_game_swf(item["target"]))
            elif item["name"] == "engine" and item["kind"] == "engine-package":
                candidates = [item["target"] / "GEM.exe", item["target"] / "ruffle.exe"]
                candidates = [candidate for candidate in candidates if candidate.is_file()]
                if not candidates:
                    candidates = list(item["target"].rglob("GEM.exe")) + list(item["target"].rglob("ruffle.exe"))
                if candidates:
                    payload_hash = pc_update.sha256_file(candidates[0])
            pc_update.record_installed(self.state, item["name"], item["entry"], payload_sha256=payload_hash)
            pc_update.save_state(self.state, self.data_dir)

        if launcher_item is not None:
            stage = next(stage for item, stage in staged if item is launcher_item)
            launcher_was_running = bool(self.launcher_pid and process_exists(self.launcher_pid))
            try:
                self._install_launcher(stage)
            except Exception:
                # If the old launcher had to close and installation failed,
                # bring back an existing executable instead of leaving the user
                # with only an error window.
                if launcher_was_running and not process_exists(self.launcher_pid) and self.launcher_exe.exists():
                    self._restart_launcher()
                raise
            pc_update.record_installed(self.state, "launcher", launcher_item["entry"])
            pc_update.save_state(self.state, self.data_dir)
            # Restart only after the new version is recorded, so the new
            # launcher does not immediately see a stale pending plan.
            self._restart_launcher()
        self.log("Update completed successfully")
        return plan


class UpdaterApp:
    def __init__(self, root: tk.Tk, manager: UpdateManager, check_only: bool = False) -> None:
        self.root = root
        self.manager = manager
        self.check_only = check_only
        self.root.title(f"GEM Updater · stable v{pc_update.UPDATER_VERSION}")
        self.root.geometry("720x460")
        self.root.minsize(620, 400)
        self.root.configure(bg="#e7ebf2")
        try:
            icon = tk.PhotoImage(file=str(_SOURCE_ROOT / "assets" / "icons" / "updater.png"))
            self.root.iconphoto(True, icon)
            self.icon = icon
        except Exception:
            pass

        header = tk.Frame(root, bg="#e7ebf2", padx=24, pady=18)
        header.pack(fill="x")
        tk.Label(header, text="GEM UPDATER", font=("Segoe UI", 18, "bold"), fg="#34465e", bg="#e7ebf2").pack(anchor="w")
        tk.Label(header, text="Stable channel · self-update disabled", font=("Segoe UI", 10), fg="#71809a", bg="#e7ebf2").pack(anchor="w", pady=(3, 0))

        self.status = tk.StringVar(value="Проверка компонентов...")
        tk.Label(root, textvariable=self.status, font=("Segoe UI", 11, "bold"), fg="#40536d", bg="#e7ebf2", anchor="w").pack(fill="x", padx=24, pady=(8, 12))
        self.progress = ttk.Progressbar(root, mode="indeterminate")
        self.progress.pack(fill="x", padx=24, pady=(0, 14))
        self.log_box = scrolledtext.ScrolledText(root, height=14, wrap="word", bg="#f2f5f9", fg="#40536d", font=("Consolas", 9), relief="flat", state="disabled", insertbackground="#71809a")
        self.log_box.pack(fill="both", expand=True, padx=24, pady=(0, 14))
        footer = tk.Frame(root, bg="#e7ebf2", padx=24, pady=12)
        footer.pack(fill="x")
        tk.Button(footer, text="Закрыть", command=self.root.destroy, bg="#e7ebf2", fg="#40536d", relief="flat", padx=18, pady=7).pack(side="right")
        file_logger = self.manager.logger

        def logged(message: str) -> None:
            file_logger(message)
            self.log(message)

        self.manager.logger = logged
        threading.Thread(target=self._run, daemon=True).start()

    def log(self, message: str) -> None:
        def append() -> None:
            try:
                self.log_box.configure(state="normal")
                self.log_box.insert("end", message + "\n")
                self.log_box.see("end")
                self.log_box.configure(state="disabled")
            except tk.TclError:
                pass
        try:
            self.root.after(0, append)
        except tk.TclError:
            pass

    def _run(self) -> None:
        try:
            plan = self.manager.run(check_only=self.check_only)
            message = "Все компоненты актуальны" if not plan else f"Обновлено: {', '.join(item['name'] for item in plan)}"
            self.root.after(0, lambda: self.status.set(message))
        except Exception as exc:
            self.manager.log(f"ERROR: {exc}")
            self.root.after(0, lambda: self.status.set(f"Ошибка обновления: {exc}"))
        finally:
            try:
                self.root.after(0, self.progress.stop)
            except tk.TclError:
                pass

    def start(self) -> None:
        try:
            self.progress.start(12)
        except tk.TclError:
            pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="GEM.Updater.exe", description="Stable Wheely Remastered updater")
    parser.add_argument("--manifest-url", default=pc_update.DEFAULT_MANIFEST_URL)
    parser.add_argument("--app-dir", type=Path, default=DEFAULT_APP_DIR)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--launcher-pid", type=int, default=0)
    parser.add_argument("--launcher-exe", type=Path)
    parser.add_argument("--no-restart", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--headless", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    manager = UpdateManager(
        app_dir=args.app_dir,
        data_dir=args.data_dir,
        manifest_url=args.manifest_url,
        launcher_pid=args.launcher_pid,
        launcher_exe=args.launcher_exe,
        restart_launcher=not args.no_restart,
    )
    if args.headless or tk is None:
        try:
            plan = manager.run(check_only=args.check_only)
            print("Pending: " + (", ".join(item["name"] for item in plan) or "none"))
            return 0
        except Exception as exc:
            manager.log(f"ERROR: {exc}")
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
    root = tk.Tk()
    app = UpdaterApp(root, manager, check_only=args.check_only)
    app.start()
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
