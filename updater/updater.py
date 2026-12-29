#!/usr/bin/env python3
"""Secure GEM Updater for Wheely Remastered 2.0.0.

It updates the launcher, engine, game, License.grp and additional components.
An explicit manifest updater entry can also replace GEM.Updater.exe through a
copied helper, so a running Windows executable is never overwritten directly.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
    from launcher import neo_ui
except ImportError:  # Keep headless update checks usable without Tk/Pillow.
    neo_ui = None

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
                # ACCESS_DENIED means a process may exist but cannot be queried;
                # fail closed instead of treating it as safely exited.
                last_error = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
                return last_error == 5
            try:
                code = ctypes.c_uint32()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    last_error = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
                    return last_error == 5
                return code.value == 259  # STILL_ACTIVE
            finally:
                try:
                    kernel32.CloseHandle(handle)
                except OSError:
                    pass
        except PermissionError:
            return True
        except (AttributeError, OSError):
            return False
    if os.name != "nt":
        try:
            stat_line = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
            if stat_line.rsplit(")", 1)[1].split()[0] == "Z":
                return False
        except (OSError, IndexError):
            pass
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


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _reject_symlink_aliases(path: Path) -> Path:
    """Compatibility wrapper around the shared no-symlink path validator."""
    return pc_update._path_without_aliases(Path(path))


def atomic_replace_file(
    stage: Path,
    target: Path,
    expected_sha256: str,
    *,
    allowed_roots: tuple[Path, ...] | None = None,
    on_installed=None,
) -> None:
    """Verify and atomically replace a file, restoring the old file on failure.

    The payload is copied to a sibling temporary file so the final ``os.replace``
    is same-filesystem even when ``runtime`` is on another volume.  A rollback
    copy is retained until the installed hash has been verified.  ``allowed_roots``
    is used by the self-update helper to enforce the installation boundary.
    """
    stage = _reject_symlink_aliases(Path(stage))
    target = _reject_symlink_aliases(Path(target))
    if os.path.normcase(str(stage)) == os.path.normcase(str(target)):
        raise pc_update.UpdateError("Staged payload and update target must be different files")
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
        raise pc_update.UpdateError("A valid SHA-256 is required for atomic replacement")
    expected = expected_sha256.lower()
    if not stage.is_file():
        raise pc_update.UpdateError("Staged updater is missing")
    if not hmac.compare_digest(pc_update.sha256_file(stage).lower(), expected):
        raise pc_update.UpdateError("Staged updater failed its SHA-256 check")
    if target.exists() and not target.is_file():
        raise pc_update.UpdateError("Updater target is not a regular file")
    if allowed_roots is not None:
        for root in allowed_roots:
            root = Path(root).resolve()
            if target != root and _within(target, root):
                break
        else:
            raise pc_update.UpdateError("Update target escapes the installation directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Recheck after creating the parent directory; a symlink must not be
    # introduced between validation and the atomic replacement.
    target = _reject_symlink_aliases(target)

    backup: Path | None = None
    backup_hash = ""
    if target.exists():
        descriptor, backup_name = tempfile.mkstemp(
            prefix=f".{target.name}.backup-", dir=target.parent,
        )
        os.close(descriptor)
        backup = Path(backup_name)
        shutil.copy2(target, backup)
        backup_hash = pc_update.sha256_file(backup).lower()

    temporary: Path | None = None
    preserve_backup = False
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.new-", dir=target.parent,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        shutil.copy2(stage, temporary)
        if not hmac.compare_digest(pc_update.sha256_file(temporary).lower(), expected):
            raise pc_update.UpdateError("Staged updater changed before installation")
        if target.exists():
            shutil.copymode(target, temporary)
        os.replace(temporary, target)
        temporary = None
        if not hmac.compare_digest(pc_update.sha256_file(target).lower(), expected):
            raise pc_update.UpdateError("Installed updater failed its SHA-256 check")
        if on_installed is not None:
            # State recording is part of the same transaction.  If it fails,
            # the exception handler below restores the previous executable.
            on_installed()
    except Exception:
        # Do not assume os.replace failed atomically on every platform: compare
        # the current target with the rollback hash and restore when necessary.
        try:
            target_matches_backup = bool(
                backup is not None and backup.exists() and target.exists()
                and hmac.compare_digest(pc_update.sha256_file(target).lower(), backup_hash)
            )
            if backup is not None and backup.exists() and not target_matches_backup:
                os.replace(backup, target)
            elif backup is None and target.exists():
                # With no previous file, remove only the payload we installed;
                # never delete an unrelated file which appeared concurrently.
                if hmac.compare_digest(pc_update.sha256_file(target).lower(), expected):
                    target.unlink()
        except Exception:
            preserve_backup = True
        raise
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        if backup is not None and backup.exists() and not preserve_backup:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass


def _wait_for_old_updater(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        raise pc_update.UpdateError("Invalid old updater process ID")
    deadline = time.monotonic() + 90
    while process_exists(pid):
        if time.monotonic() >= deadline:
            raise pc_update.UpdateError("Timed out waiting for the old updater to exit")
        time.sleep(0.2)
    # A PyInstaller onefile bootloader can release the image handle just after
    # its Python child exits.  The replacement retry below covers that interval.
    time.sleep(1.0)


def run_self_update_job(job_path: Path) -> int:
    """Run the copied-helper half of an explicit updater self-update.

    All paths, trust markers, hashes, and restart arguments are validated before
    the old process is allowed to exit.  The helper then waits for that process,
    verifies the payload again, atomically replaces the canonical EXE, records
    state, and starts the new updater.
    """
    job_path = _reject_symlink_aliases(Path(job_path))
    try:
        job = json.loads(job_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise pc_update.UpdateError("Cannot read self-update job") from exc
    if (
        not isinstance(job, dict)
        or job.get("format") != 1
        or job.get("trusted_updater") is not True
    ):
        raise pc_update.UpdateError("Invalid or untrusted self-update job")

    paths: dict[str, Path] = {}
    for key in ("app_dir", "data_dir", "target", "stage"):
        value = job.get(key)
        if not isinstance(value, str) or not value or not Path(value).is_absolute():
            raise pc_update.UpdateError(f"Self-update job has an invalid {key}")
        paths[key] = _reject_symlink_aliases(Path(value))
    app_dir = paths["app_dir"]
    data_dir = paths["data_dir"]
    target = paths["target"]
    stage = paths["stage"]
    pid = job.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        raise pc_update.UpdateError("Self-update job has an invalid old-process PID")
    staging = _reject_symlink_aliases(data_dir / "updates")
    if job_path.parent != staging or stage.parent != staging or not _within(stage, staging):
        raise pc_update.UpdateError("Self-update job or stage escapes the staging directory")
    if getattr(sys, "frozen", False):
        # In a frozen build the copied helper must be the one staged beside the
        # job, not an unrelated executable invoked with a crafted job path.
        if Path(sys.executable).resolve().parent != staging:
            raise pc_update.UpdateError("Self-update helper is outside the staging directory")

    entry = job.get("entry")
    if not isinstance(entry, dict) or not isinstance(entry.get("url"), str) or not entry["url"]:
        raise pc_update.UpdateError("Self-update job has no updater manifest entry")
    if entry.get("self_update", True) is not True:
        raise pc_update.UpdateError("Self-update is disabled for this entry")
    if urllib.parse.urlparse(entry["url"]).scheme.lower() != "https":
        raise pc_update.UpdateError("Updater downloads require HTTPS")
    manifest_url = job.get("manifest_url")
    if not isinstance(manifest_url, str) or urllib.parse.urlparse(manifest_url).scheme.lower() != "https":
        raise pc_update.UpdateError("Self-update manifest URL must use HTTPS")
    expected_target, kind = pc_update.update_target(
        "updater", entry, app_dir, data_dir, trusted_updater=True,
    )
    if kind != "file" or target != expected_target:
        raise pc_update.UpdateError("Self-update target does not match the explicit manifest entry")
    expected = job.get("sha256")
    entry_hash = entry.get("sha256")
    if (
        not isinstance(expected, str)
        or not re.fullmatch(r"[0-9a-fA-F]{64}", expected)
        or not isinstance(entry_hash, str)
        or not hmac.compare_digest(expected.lower(), entry_hash.lower())
    ):
        raise pc_update.UpdateError("Self-update job and manifest hashes differ")
    expected = expected.lower()
    if not stage.is_file() or not hmac.compare_digest(pc_update.sha256_file(stage).lower(), expected):
        raise pc_update.UpdateError("Staged updater failed its SHA-256 check")
    expected_size = entry.get("size")
    if expected_size is not None and (
        not isinstance(expected_size, int)
        or isinstance(expected_size, bool)
        or expected_size <= 0
    ):
        raise pc_update.UpdateError("Self-update job has an invalid payload size")
    if expected_size is not None and stage.stat().st_size != expected_size:
        raise pc_update.UpdateError("Staged updater size does not match the manifest")

    launcher_value = job.get("launcher_exe")
    launcher_path: Path | None = None
    if launcher_value is not None:
        if not isinstance(launcher_value, str) or not launcher_value:
            raise pc_update.UpdateError("Self-update job has an invalid launcher path")
        launcher_path = _reject_symlink_aliases(Path(launcher_value))
        if (
            launcher_path.parent != app_dir
            or launcher_path.name.lower() not in {
                pc_update.LAUNCHER_EXE_NAME.lower(),
                pc_update.LEGACY_LAUNCHER_EXE_NAME.lower(),
            }
        ):
            raise pc_update.UpdateError("Self-update job has an unsafe launcher path")
    launcher_pid = job.get("launcher_pid", 0)
    if not isinstance(launcher_pid, int) or isinstance(launcher_pid, bool) or launcher_pid < 0:
        raise pc_update.UpdateError("Self-update job has an invalid launcher PID")
    restart_launcher = job.get("restart_launcher", True)
    restart_after = job.get("restart_launcher_after_update", False)
    headless = job.get("headless", False)
    if not all(isinstance(value, bool) for value in (restart_launcher, restart_after, headless)):
        raise pc_update.UpdateError("Self-update job has invalid restart flags")
    if restart_after and not restart_launcher:
        raise pc_update.UpdateError("Launcher restart cannot be requested while restart is disabled")

    command = [str(target), "--app-dir", str(app_dir), "--data-dir", str(data_dir)]
    command.extend(("--manifest-url", manifest_url))
    if launcher_path is not None:
        command.extend(("--launcher-exe", str(launcher_path)))
    if launcher_pid:
        command.extend(("--launcher-pid", str(launcher_pid)))
    if not restart_launcher:
        command.append("--no-restart")
    elif restart_after:
        command.append("--restart-launcher-after-update")
    if headless:
        command.append("--headless")

    _wait_for_old_updater(pid)
    # Recheck paths and payload after the wait: the old process may have exited
    # slowly, and a staging file or target symlink must not be swapped in between.
    stage = _reject_symlink_aliases(stage)
    target = _reject_symlink_aliases(target)
    if target != expected_target or not stage.is_file():
        raise pc_update.UpdateError("Self-update target or stage changed while waiting")
    if not hmac.compare_digest(pc_update.sha256_file(stage).lower(), expected):
        raise pc_update.UpdateError("Staged updater changed while waiting")

    previous_state = copy.deepcopy(pc_update.load_state(data_dir))
    rollback: Path | None = None
    rollback_hash = ""
    if target.exists():
        descriptor, rollback_name = tempfile.mkstemp(
            prefix=".GEM.Updater.rollback-", suffix=".exe", dir=staging,
        )
        os.close(descriptor)
        rollback = Path(rollback_name)
        try:
            shutil.copy2(target, rollback)
            rollback_hash = pc_update.sha256_file(rollback).lower()
        except Exception:
            try:
                rollback.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    recovery_failed = False
    state_write_attempted = False
    try:
        for attempt in range(20):
            try:
                atomic_replace_file(stage, target, expected, allowed_roots=(app_dir,))
                break
            except OSError:
                if attempt == 19:
                    raise
                time.sleep(0.25)

        state_write_attempted = True
        state = copy.deepcopy(previous_state)
        pc_update.record_installed(state, "updater", entry)
        pc_update.save_state(state, data_dir)
        subprocess.Popen(
            command,
            cwd=str(app_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **windows_no_console_kwargs(),
        )
    except Exception as update_error:
        recovery_errors: list[str] = []
        try:
            if rollback is not None:
                current_hash = pc_update.sha256_file(target).lower() if target.is_file() else ""
                if current_hash != rollback_hash:
                    # Never overwrite a concurrently changed, unrelated file.
                    if current_hash not in ("", expected):
                        recovery_errors.append("EXE rollback: target changed concurrently")
                    else:
                        atomic_replace_file(rollback, target, rollback_hash, allowed_roots=(app_dir,))
            elif target.is_file():
                current_hash = pc_update.sha256_file(target).lower()
                if current_hash == expected:
                    target.unlink()
                elif current_hash:
                    recovery_errors.append("EXE rollback: new target changed concurrently")
        except Exception as recovery_error:
            recovery_errors.append(f"EXE rollback: {recovery_error}")
        if state_write_attempted:
            try:
                pc_update.save_state(previous_state, data_dir)
            except Exception as recovery_error:
                recovery_errors.append(f"state rollback: {recovery_error}")
        recovery_failed = bool(recovery_errors)
        if recovery_errors:
            raise pc_update.UpdateError(
                "Self-update failed and rollback was incomplete: " + "; ".join(recovery_errors)
            ) from update_error
        raise
    finally:
        if rollback is not None and not recovery_failed:
            try:
                rollback.unlink(missing_ok=True)
            except OSError:
                pass

    # Consume payload and job only after the new updater was started.  On a
    # failure they remain available for diagnosis or a safe retry.
    for consumed in (stage, job_path):
        try:
            consumed.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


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
        headless: bool = False,
        restart_launcher_after_update: bool = False,
    ) -> None:
        self.app_dir = _reject_symlink_aliases(Path(app_dir or DEFAULT_APP_DIR).absolute())
        self.data_dir = _reject_symlink_aliases(
            Path(data_dir or (self.app_dir / "runtime")).absolute()
        )
        self.manifest_url = manifest_url
        self.logger = logger or self._file_logger
        self.launcher_pid = int(launcher_pid or 0)
        self.launcher_exe = (
            _reject_symlink_aliases(Path(launcher_exe).absolute())
            if launcher_exe else _reject_symlink_aliases(self.app_dir / pc_update.LAUNCHER_EXE_NAME)
        )
        self.restart_launcher = restart_launcher
        self.headless = bool(headless)
        self.restart_launcher_after_update = bool(restart_launcher_after_update)
        self.self_update_handed_off = False
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir = _reject_symlink_aliases(self.data_dir)
        self.staging = _reject_symlink_aliases(self.data_dir / "updates")
        self.staging.mkdir(parents=True, exist_ok=True)
        self.staging = _reject_symlink_aliases(self.staging)
        if self.staging.parent != self.data_dir:
            raise pc_update.UpdateError("Updater staging directory escaped the data directory")
        self.exit_file = _reject_symlink_aliases(self.data_dir / "updater-exit")
        self.own_executable = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else Path(__file__).resolve()
        self.state = pc_update.load_state(self.data_dir)
        self.state.setdefault("launcher_version", pc_update.LAUNCHER_VERSION)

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
        if not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix):
            suffix = ".bin"
        safe = "".join(character if character.isalnum() or character in "-_." else "_" for character in name) or "component"
        identity = f"{name}\0{entry.get('url', '')}".encode("utf-8")
        unique = hashlib.sha256(identity).hexdigest()[:12]
        return self.staging / f"{safe}-{unique}{suffix}"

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
            expected_size=entry.get("size"),
        )
        kind = item["kind"]
        if name == "license":
            expected_size = entry.get("size")
            if expected_size is None:
                expected_size = pc_license.LICENSE_SIZE
            if not pc_license.verify_license(stage, expected_size=expected_size):
                raise pc_update.UpdateError("Downloaded License.grp failed authentication")
        elif kind == "game-package":
            # Validate before touching the installed game.
            pc_update.extract_w2r_package(stage, self.staging / f"{name}-package")
        elif name == "game" and str(stage).lower().endswith(".swf"):
            if not pc_update.valid_swf(stage):
                raise pc_update.UpdateError("Downloaded game is not a valid SWF")
        elif kind == "engine-package":
            try:
                with zipfile.ZipFile(stage) as archive:
                    seen: set[str] = set()
                    has_core = False
                    for info in archive.infolist():
                        relative = pc_update._archive_path(info)
                        key = pc_update._normalized_name("/".join(relative.parts))
                        if key in seen:
                            raise pc_update.UpdateError(f"Duplicate engine package entry: {info.filename!r}")
                        seen.add(key)
                        normalized = "/".join(relative.parts).lower()
                        if not info.is_dir() and (
                            normalized == "gem.exe"
                            or normalized.endswith("/gem.exe")
                            or normalized == "ruffle.exe"
                            or normalized.endswith("/ruffle.exe")
                        ):
                            has_core = True
                    bad_member = archive.testzip()
                    if bad_member is not None:
                        raise pc_update.UpdateError(f"Damaged engine package member: {bad_member}")
            except (zipfile.BadZipFile, OSError) as exc:
                raise pc_update.UpdateError(f"Cannot validate engine package: {exc}") from exc
            if not has_core:
                raise pc_update.UpdateError("Engine package does not contain GEM.exe or ruffle.exe")
        return stage

    def _assert_not_self(self, target: Path, allow_self: bool = False) -> None:
        resolved = _reject_symlink_aliases(Path(target))
        is_updater = resolved == self.own_executable or pc_update._updater_artifact_name(resolved.name)
        if is_updater and not allow_self:
            raise pc_update.UpdateError("Refusing to replace the updater outside its explicit update flow")
        if resolved == self.staging or _within(resolved, self.staging):
            raise pc_update.UpdateError("Refusing to replace files inside the updater staging directory")
        if allow_self and not pc_update._canonical_updater_name(resolved.name):
            raise pc_update.UpdateError("Explicit self-update requires canonical GEM.Updater.exe")
        allowed_roots = (self.app_dir.resolve(), self.data_dir.resolve())
        if not any(resolved != root and _within(resolved, root) for root in allowed_roots):
            raise pc_update.UpdateError("Update target escapes the installation directory")

    def _install_file(
        self,
        stage: Path,
        target: Path,
        expected_sha256: str,
        allow_self: bool = False,
        on_installed=None,
    ) -> None:
        self._assert_not_self(target, allow_self=allow_self)
        atomic_replace_file(
            stage,
            target,
            expected_sha256,
            allowed_roots=(self.app_dir, self.data_dir),
            on_installed=on_installed,
        )
        # Match the old consume-on-install behavior while retaining the staged
        # file on failure for diagnosis or retry.
        try:
            Path(stage).unlink(missing_ok=True)
        except OSError:
            pass

    def _prepare_engine_package(self, temporary: Path) -> None:
        """Validate and canonicalize an engine package before commit."""
        candidates = pc_update.engine_payload_candidates(temporary)
        if not candidates:
            raise pc_update.UpdateError("Engine package does not contain GEM.exe or ruffle.exe")
        selected = candidates[0]
        canonical_name = "GEM.exe" if selected.name.casefold() == "gem.exe" else "ruffle.exe"
        canonical = temporary / canonical_name
        if selected == canonical:
            return
        # Do not overwrite a different core executable while creating the
        # launcher's canonical top-level name.  This check runs in the temporary
        # directory, so a failure leaves the installed engine untouched.
        if canonical.exists() or canonical.is_symlink():
            raise pc_update.UpdateError("Engine package has ambiguous core executables")
        selected.replace(canonical)

    def _install_package(self, stage: Path, item: dict, on_installed=None) -> None:
        target = item["target"]
        self._assert_not_self(target)
        kind = item["kind"]
        name = item["name"]
        if kind in ("engine-package", "game-package"):
            # A downloaded stage is not trusted merely because it was checked
            # earlier.  Recheck its outer hash immediately before extraction.
            stage = _reject_symlink_aliases(Path(stage))
            if not _within(stage, self.staging) or not stage.is_file():
                raise pc_update.UpdateError("Package stage is outside the updater staging directory")
            expected_hash = item["entry"].get("sha256")
            if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_hash):
                raise pc_update.UpdateError(f"Missing or invalid SHA-256 for {name}")
            if not hmac.compare_digest(pc_update.sha256_file(stage).lower(), expected_hash.lower()):
                raise pc_update.UpdateError(f"Staged package failed its SHA-256 check: {name}")

            def committed(installed_target: Path) -> None:
                payload_hash = None
                if kind == "game-package":
                    payload_hash = pc_update.sha256_file(pc_update.data_game_swf(installed_target))
                else:
                    candidates = pc_update.engine_payload_candidates(installed_target)
                    if not candidates:
                        raise pc_update.UpdateError("Installed engine package has no executable core")
                    payload_hash = pc_update.sha256_file(candidates[0])
                if on_installed is not None:
                    on_installed(payload_hash)

            if kind == "game-package":
                pc_update.extract_w2r_package(
                    stage, target, on_committed=committed if on_installed is not None else None,
                )
            else:
                pc_update.extract_zip_safely(
                    stage,
                    target,
                    prepare=self._prepare_engine_package,
                    on_committed=committed if on_installed is not None else None,
                )
        else:
            file_callback = None
            if on_installed is not None:
                def file_callback() -> None:
                    on_installed(None)
            self._install_file(
                stage, target, str(item["entry"].get("sha256", "")), on_installed=file_callback,
            )
        self.log(f"Installed {name}")

    def _record_state(self, name: str, entry: dict, payload_sha256: str | None = None) -> None:
        """Record a component without leaving new state after a failed write."""
        previous = copy.deepcopy(self.state)
        updated = copy.deepcopy(previous)
        pc_update.record_installed(updated, name, entry, payload_sha256=payload_sha256)
        try:
            pc_update.save_state(updated, self.data_dir)
        except Exception as update_error:
            try:
                pc_update.save_state(previous, self.data_dir)
            except Exception as recovery_error:
                raise pc_update.UpdateError(
                    f"Could not record {name} state or restore the previous state: {recovery_error}"
                ) from update_error
            raise pc_update.UpdateError(f"Could not record {name} state") from update_error
        self.state = updated

    def _wait_for_launcher_exit(self) -> None:
        if not self.launcher_pid or not process_exists(self.launcher_pid):
            return
        self.exit_file.parent.mkdir(parents=True, exist_ok=True)
        self.exit_file = _reject_symlink_aliases(self.exit_file)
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

    def _install_launcher(self, stage: Path, entry: dict, on_installed=None) -> None:
        target = self.launcher_exe
        self._assert_not_self(target)
        # A running Windows executable cannot be replaced.  Ask the launcher to
        # close, wait for it, then atomically install the verified new one.
        self._wait_for_launcher_exit()
        for attempt in range(20):
            try:
                self._install_file(
                    stage, target, str(entry.get("sha256", "")), on_installed=on_installed,
                )
                break
            except OSError:
                if attempt == 19:
                    raise
                time.sleep(0.5)

    def _schedule_self_update(
        self,
        stage: Path,
        item: dict,
        *,
        restart_launcher_after_update: bool = False,
        on_installed=None,
    ) -> bool:
        """Install directly where possible, or hand off to a copied helper.

        Returns True when a helper will finish the update and restart the
        updater.  The caller must not record the new version in that case.
        """
        if item.get("name") != "updater" or item.get("trusted_updater") is not True:
            raise pc_update.UpdateError("Only an explicit trusted top-level updater item can self-update")
        target = Path(item["target"]).resolve()
        expected_target, kind = pc_update.update_target(
            "updater", item["entry"], self.app_dir, self.data_dir, trusted_updater=True,
        )
        if kind != "file" or target != expected_target:
            raise pc_update.UpdateError("Self-update target is not the explicit manifest target")
        self._assert_not_self(target, allow_self=True)
        expected_hash = str(item["entry"].get("sha256", "")).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
            raise pc_update.UpdateError("Self-update entry has no valid SHA-256")
        if not Path(stage).is_file() or not hmac.compare_digest(
            pc_update.sha256_file(stage).lower(), expected_hash,
        ):
            raise pc_update.UpdateError("Staged updater failed its SHA-256 check")
        if os.name != "nt" or not getattr(sys, "frozen", False):
            self._install_file(
                stage, target, expected_hash, allow_self=True, on_installed=on_installed,
            )
            return False
        if not self.own_executable.is_file():
            raise pc_update.UpdateError("Cannot copy the running updater for self-update")
        unique = f"{os.getpid()}-{time.time_ns()}"
        helper = _reject_symlink_aliases(self.staging / f"GEM.Updater.helper-{unique}.exe")
        shutil.copy2(self.own_executable, helper)
        job = {
            "format": 1,
            "trusted_updater": True,
            "pid": os.getpid(),
            "app_dir": str(self.app_dir),
            "data_dir": str(self.data_dir),
            "target": str(target),
            "stage": str(Path(stage).resolve()),
            "sha256": expected_hash,
            "entry": item["entry"],
            "manifest_url": self.manifest_url,
            "launcher_pid": self.launcher_pid,
            "launcher_exe": str(self.launcher_exe),
            "restart_launcher": self.restart_launcher,
            "restart_launcher_after_update": bool(
                restart_launcher_after_update or self.restart_launcher_after_update
            ) and self.restart_launcher,
            "headless": self.headless,
        }
        job_path = _reject_symlink_aliases(self.staging / f"self-update-{unique}.json")
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            subprocess.Popen(
                [str(helper), "--self-update-job", str(job_path)],
                cwd=str(self.app_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **windows_no_console_kwargs(),
            )
        except Exception:
            job_path.unlink(missing_ok=True)
            helper.unlink(missing_ok=True)
            raise
        # The GUI uses this flag to close the old process after the handoff;
        # headless mode returns from main naturally.
        self.self_update_handed_off = True
        self.log(f"Updater self-update staged; helper will install {target.name}")
        return True

    def run(self, check_only: bool = False) -> list[dict]:
        self.log(f"GEM Updater {pc_update.UPDATER_VERSION}; SHA-256 verified updates")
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
            if self.restart_launcher_after_update:
                self._restart_launcher()
            return []

        # Download and authenticate everything before replacing any component.
        staged: list[tuple[dict, Path]] = []
        for item in plan:
            staged.append((item, self._download_and_validate(item)))

        launcher_item = next((item for item, _ in staged if item["name"] == "launcher"), None)
        updater_item = next((item for item, _ in staged if item["name"] == "updater"), None)
        if updater_item is not None:
            self.log("Explicit top-level updater self-update requested")
        for item, stage in staged:
            if item["name"] in ("launcher", "updater"):
                continue

            package_state_recorded = [False]

            def record_package(payload_hash, item=item) -> None:
                self._record_state(item["name"], item["entry"], payload_sha256=payload_hash)
                package_state_recorded[0] = True

            self._install_package(stage, item, on_installed=record_package)
            if not package_state_recorded[0]:
                # Compatibility for private-installer mocks/legacy callers.
                payload_hash = None
                if item["name"] == "game" and item["kind"] == "game-package":
                    payload_hash = pc_update.sha256_file(pc_update.data_game_swf(item["target"]))
                elif item["name"] == "engine" and item["kind"] == "engine-package":
                    candidates = pc_update.engine_payload_candidates(item["target"])
                    if candidates:
                        payload_hash = pc_update.sha256_file(candidates[0])
                record_package(payload_hash)

        launcher_needs_restart = False
        if launcher_item is not None:
            stage = next(stage for item, stage in staged if item is launcher_item)
            launcher_was_running = bool(self.launcher_pid and process_exists(self.launcher_pid))
            launcher_state_recorded = False

            def record_launcher() -> None:
                nonlocal launcher_state_recorded
                self._record_state("launcher", launcher_item["entry"])
                launcher_state_recorded = True

            try:
                self._install_launcher(
                    stage, launcher_item["entry"], on_installed=record_launcher,
                )
                # Keep compatibility with callers/tests that replace the
                # private installer with a mock; real installs use the callback.
                if not launcher_state_recorded:
                    record_launcher()
                launcher_needs_restart = True
            except Exception:
                # If the old launcher had to close and installation failed,
                # bring back an existing executable instead of leaving the user
                # with only an error window.
                if launcher_was_running and not process_exists(self.launcher_pid) and self.launcher_exe.exists():
                    self._restart_launcher()
                raise

        if updater_item is not None:
            stage = next(stage for item, stage in staged if item is updater_item)
            updater_state_recorded = False

            def record_updater() -> None:
                nonlocal updater_state_recorded
                self._record_state("updater", updater_item["entry"])
                updater_state_recorded = True

            try:
                # Do not start a new launcher while the old updater is still
                # alive.  If both are pending, the helper's new updater restarts
                # it only after the updater state has been recorded.
                helper_finished = self._schedule_self_update(
                    stage,
                    updater_item,
                    restart_launcher_after_update=launcher_needs_restart,
                    on_installed=record_updater,
                )
                if helper_finished:
                    self.log("Other components are installed; the new updater will finish the update")
                    return plan
                if not updater_state_recorded:
                    record_updater()
            except Exception:
                if launcher_needs_restart:
                    self._restart_launcher()
                raise

        # Restart only after all state writes are complete.  A handoff returns
        # above; the new updater receives the deferred restart request instead.
        if launcher_needs_restart or self.restart_launcher_after_update:
            self._restart_launcher()
        self.log("Update completed successfully")
        return plan


class UpdaterApp:
    """Modern, dependency-light Tk interface for the updater."""

    BG = "#f3f6fb"
    CARD = "#ffffff"
    NAVY = "#172554"
    TEXT = "#24344d"
    MUTED = "#71809a"
    GREEN = "#16836a"

    def __init__(self, root: tk.Tk, manager: UpdateManager, check_only: bool = False) -> None:
        self.root = root
        self.manager = manager
        self.check_only = check_only
        self.root.title(f"GEM Updater · v{pc_update.UPDATER_VERSION}")
        self.root.geometry("780x540")
        self.root.minsize(680, 460)
        self.root.configure(bg=self.BG)
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)
        try:
            icon = neo_ui.photo_from_file(_SOURCE_ROOT / "assets" / "icons" / "updater.png", 64)
            if icon is not None:
                self.root.iconphoto(True, icon)
                self.icon = icon
        except Exception:
            pass

        header = tk.Frame(root, bg=self.NAVY, padx=28, pady=22)
        header.pack(fill="x")
        tk.Label(header, text="GEM UPDATER", font=("Segoe UI", 22, "bold"), fg="#ffffff", bg=self.NAVY).pack(anchor="w")
        tk.Label(
            header,
            text=f"Wheely Remastered  ·  version {pc_update.UPDATER_VERSION}",
            font=("Segoe UI", 11), fg="#c7d2fe", bg=self.NAVY,
        ).pack(anchor="w", pady=(5, 0))
        tk.Label(
            header, text="SECURE UPDATES  •  SHA-256 VERIFIED",
            font=("Segoe UI", 9, "bold"), fg="#6ee7b7", bg=self.NAVY,
        ).pack(anchor="w", pady=(12, 0))

        content = tk.Frame(root, bg=self.BG)
        content.pack(fill="both", expand=True, padx=26, pady=20)
        status_card = tk.Frame(content, bg=self.CARD, padx=18, pady=15)
        status_card.pack(fill="x")
        tk.Label(status_card, text="ОБНОВЛЕНИЕ КОМПОНЕНТОВ", font=("Segoe UI", 9, "bold"), fg=self.MUTED, bg=self.CARD).pack(anchor="w")
        self.status = tk.StringVar(value="Проверка компонентов и манифеста...")
        tk.Label(status_card, textvariable=self.status, font=("Segoe UI", 13, "bold"), fg=self.TEXT, bg=self.CARD, anchor="w").pack(anchor="w", pady=(7, 12))
        self.progress = ttk.Progressbar(status_card, mode="indeterminate")
        self.progress.pack(fill="x")

        tk.Label(content, text="ЖУРНАЛ БЕЗОПАСНОЙ УСТАНОВКИ", font=("Segoe UI", 9, "bold"), fg=self.MUTED, bg=self.BG).pack(anchor="w", pady=(18, 7))
        self.log_box = scrolledtext.ScrolledText(
            content, height=12, wrap="word", bg="#eef3fa", fg=self.TEXT,
            font=("Consolas", 9), relief="flat", borderwidth=0, state="disabled",
            insertbackground=self.NAVY, selectbackground="#d5e2f5", selectforeground=self.TEXT,
        )
        self.log_box.pack(fill="both", expand=True)

        footer = tk.Frame(root, bg=self.BG, padx=26, pady=14)
        footer.pack(fill="x")
        self.close_btn = neo_ui.neo_button(footer, "ЗАКРЫТЬ", self.root.destroy, width=142, height=48)
        self.close_btn.pack(side="right")
        self.check_btn = neo_ui.neo_button(footer, "ПРОВЕРИТЬ", self._check_again, width=150, height=48)
        self.check_btn.pack(side="right", padx=(0, 12))
        file_logger = self.manager.logger

        def logged(message: str) -> None:
            file_logger(message)
            self.log(message)

        self.manager.logger = logged
        self._running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _check_again(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            self.check_btn.configure(state="disabled")
        except tk.TclError:
            pass
        self.status.set("Повторная проверка...")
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
            if getattr(self.manager, "self_update_handed_off", False):
                # The copied helper is waiting for this PID.  Closing the old
                # GUI lets it perform the atomic EXE replacement and then start
                # the new updater; headless mode exits from main instead.
                def handoff() -> None:
                    self.status.set("Обновление передано новому GEM Updater...")
                    self.root.destroy()
                self.root.after(0, handoff)
                return
            if self.check_only:
                message = "Все компоненты актуальны" if not plan else f"Доступно обновление: {', '.join(item['name'] for item in plan)}"
            else:
                message = "Все компоненты актуальны" if not plan else f"Обновлено: {', '.join(item['name'] for item in plan)}"
            self.root.after(0, lambda: self.status.set(message))
        except Exception as exc:
            self.manager.log(f"ERROR: {exc}")
            self.root.after(0, lambda: self.status.set(f"Ошибка обновления: {exc}"))
        finally:
            self._running = False

            def finish_ui() -> None:
                try:
                    self.progress.stop()
                    self.check_btn.configure(state="normal")
                except tk.TclError:
                    pass

            try:
                self.root.after(0, finish_ui)
            except tk.TclError:
                pass

    def start(self) -> None:
        try:
            self.progress.start(12)
        except tk.TclError:
            pass



def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="GEM.Updater.exe", description="Wheely Remastered secure updater")
    parser.add_argument("--manifest-url", default=pc_update.DEFAULT_MANIFEST_URL)
    parser.add_argument("--app-dir", type=Path, default=DEFAULT_APP_DIR)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--launcher-pid", type=int, default=0)
    parser.add_argument("--launcher-exe", type=Path)
    parser.add_argument("--no-restart", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--restart-launcher-after-update", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--self-update-job", type=Path, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.self_update_job is not None:
        try:
            return run_self_update_job(args.self_update_job)
        except Exception as exc:
            print(f"Self-update failed: {exc}", file=sys.stderr)
            return 1
    manager = UpdateManager(
        app_dir=args.app_dir,
        data_dir=args.data_dir,
        manifest_url=args.manifest_url,
        launcher_pid=args.launcher_pid,
        launcher_exe=args.launcher_exe,
        restart_launcher=not args.no_restart,
        headless=args.headless or tk is None,
        restart_launcher_after_update=args.restart_launcher_after_update,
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
