#!/usr/bin/env python3
"""Shared, standard-library update primitives for Wheely PC programs.

The updater deliberately has no dependency on the launcher GUI.  All package
paths are confined to the installation directory, downloads are hashed before
installation, and the updater executable is excluded from every update plan.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

DEFAULT_MANIFEST_URL = "https://raw.githubusercontent.com/GrapeGG-developer/wheely2-remaster/main/updater/manifest.json"
LAUNCHER_VERSION = "1.7.0"
UPDATER_VERSION = "1.0.0"
LAUNCHER_EXE_NAME = "Wheely.Remastered.exe"
UPDATER_EXE_NAME = "GEM.Updater.exe"
LEGACY_LAUNCHER_EXE_NAME = "Wheely Remastered.exe"
LEGACY_UPDATER_EXE_NAME = "GEM Updater.exe"
STANDARD_COMPONENTS = ("engine", "game", "launcher", "license")
UPDATER_NAMES = {"updater", "gem updater.exe", "gem.updater.exe", "wheely updater.exe"}


class UpdateError(Exception):
    """A readable update/manifest/package error."""


class UpdateSkipped(UpdateError):
    """A remote asset is not published yet; retain the current installation."""


def version_key(value: object) -> tuple[int, ...]:
    numbers = tuple(int(part) for part in re.findall(r"\d+", str(value)))
    return numbers or (0,)


def is_newer(remote: object, current: object) -> bool:
    return version_key(remote) > version_key(current)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid_swf(path: Path) -> bool:
    try:
        with Path(path).open("rb") as stream:
            header = stream.read(8)
        return len(header) == 8 and header[:3] in (b"FWS", b"CWS", b"ZWS")
    except OSError:
        return False


def safe_relative_path(value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise UpdateError("Update path must be a non-empty string")
    name = value.replace("\\", "/")
    pure = PurePosixPath(name)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise UpdateError(f"Unsafe update path: {value!r}")
    if ":" in pure.parts[0] or pure.parts[0] == "":
        raise UpdateError(f"Unsafe update path: {value!r}")
    return Path(*pure.parts)


def _archive_path(info: zipfile.ZipInfo) -> PurePosixPath:
    name = info.filename.replace("\\", "/")
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts:
        raise UpdateError(f"Unsafe path in package: {info.filename!r}")
    if path.parts and (":" in path.parts[0] or not path.parts[0]):
        raise UpdateError(f"Unsafe path in package: {info.filename!r}")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise UpdateError(f"Symbolic links are not allowed: {info.filename!r}")
    return path


def extract_zip_safely(archive_path: Path, destination: Path) -> None:
    """Extract a ZIP transactionally, without allowing path traversal."""
    archive_path = Path(archive_path)
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent))
    backup: Path | None = None
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            names: set[str] = set()
            for info in archive.infolist():
                relative = _archive_path(info)
                normalized = "/".join(relative.parts)
                if normalized in names:
                    raise UpdateError(f"Duplicate package entry: {info.filename!r}")
                names.add(normalized)
                target = temporary.resolve().joinpath(*relative.parts).resolve()
                if target != temporary.resolve() and temporary.resolve() not in target.parents:
                    raise UpdateError(f"Package entry escapes destination: {info.filename!r}")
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
        raise UpdateError(f"Cannot unpack {archive_path.name}: {exc}") from exc
    except Exception as exc:
        shutil.rmtree(temporary, ignore_errors=True)
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError(f"Cannot unpack {archive_path.name}: {exc}") from exc


def _read_package_manifest(archive: zipfile.ZipFile, name: str) -> dict:
    try:
        value = json.loads(archive.read(name).decode("utf-8"))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError(f"Invalid {name} in package") from exc
    if not isinstance(value, dict):
        raise UpdateError(f"Invalid {name} in package")
    return value


def _verify_package_entry(archive: zipfile.ZipFile, manifest: dict, entry: str) -> None:
    path = PurePosixPath(entry)
    if not entry or path.is_absolute() or ".." in path.parts:
        raise UpdateError(f"Invalid package entry: {entry!r}")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise UpdateError("Package manifest has no valid files table")
    metadata = files.get(entry)
    if not isinstance(metadata, dict):
        raise UpdateError(f"Package does not describe {entry}")
    try:
        data = archive.read(entry)
    except KeyError as exc:
        raise UpdateError(f"Package entry is missing: {entry}") from exc
    if "size" in metadata and len(data) != metadata["size"]:
        raise UpdateError(f"Size mismatch for {entry}")
    expected = metadata.get("sha256")
    if expected and not hmac.compare_digest(hashlib.sha256(data).hexdigest(), str(expected).lower()):
        raise UpdateError(f"SHA-256 mismatch for {entry}")


def _verify_all_package_files(archive: zipfile.ZipFile, manifest: dict) -> None:
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise UpdateError("Package manifest has no files table")
    for entry in files:
        _verify_package_entry(archive, manifest, entry)
    # Do not silently install unaudited extra files.
    archived = {info.filename.replace("\\", "/") for info in archive.infolist() if not info.is_dir()}
    # The package descriptor itself is metadata, not a payload file.
    archived -= {"manifest.json", "gem.json"}
    described = set(files)
    if archived != described:
        raise UpdateError("Package contains files missing from its manifest")


def extract_w2r_package(package: Path, destination: Path) -> Path:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _read_package_manifest(archive, "manifest.json")
            if manifest.get("format") != "w2r":
                raise UpdateError("Not a W2R package")
            entry = manifest.get("entry", "game/game.swf")
            if not isinstance(entry, str):
                raise UpdateError("Invalid W2R entry")
            _verify_all_package_files(archive, manifest)
            _verify_package_entry(archive, manifest, entry)
    except zipfile.BadZipFile as exc:
        raise UpdateError(f"Damaged W2R package: {package.name}") from exc
    extract_zip_safely(package, destination)
    result = destination.joinpath(*PurePosixPath(entry).parts)
    if not valid_swf(result):
        raise UpdateError("Downloaded W2R entry is not a valid SWF")
    return result


def extract_flash_package(package: Path, destination: Path) -> tuple[Path, dict]:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _read_package_manifest(archive, "gem.json")
            if manifest.get("format") != "flash":
                raise UpdateError("Not a GEM Flash container")
            entry = manifest.get("entry", "core/game.swf")
            if not isinstance(entry, str):
                raise UpdateError("Invalid Flash entry")
            _verify_all_package_files(archive, manifest)
            _verify_package_entry(archive, manifest, entry)
    except zipfile.BadZipFile as exc:
        raise UpdateError(f"Damaged Flash container: {package.name}") from exc
    extract_zip_safely(package, destination)
    result = destination.joinpath(*PurePosixPath(entry).parts)
    if not valid_swf(result):
        raise UpdateError("Downloaded Flash entry is not a valid SWF")
    return result, manifest


def valid_flash_package(package: Path) -> bool:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _read_package_manifest(archive, "gem.json")
            if manifest.get("format") != "flash":
                return False
            entry = manifest.get("entry", "core/game.swf")
            if not isinstance(entry, str):
                return False
            _verify_all_package_files(archive, manifest)
            _verify_package_entry(archive, manifest, entry)
            return archive.read(entry)[:3] in (b"FWS", b"CWS", b"ZWS")
    except (OSError, zipfile.BadZipFile, UpdateError):
        return False


def package_version(package: Path) -> tuple[int, ...]:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _read_package_manifest(archive, "manifest.json")
            return version_key(manifest.get("version", "0"))
    except (OSError, zipfile.BadZipFile, UpdateError):
        return (0,)


def fetch_manifest(url: str = DEFAULT_MANIFEST_URL, timeout: float = 15) -> dict:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise UpdateError("Update manifests require HTTPS")
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "Cache-Control": "no-cache", "User-Agent": "GEM-Updater/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            value = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError(f"Cannot read update manifest: {exc}") from exc
    if not isinstance(value, dict):
        raise UpdateError("Invalid update manifest")
    return value


def _check_remote_file(url: str) -> None:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "GEM-Updater/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if response.status != 200:
                raise UpdateSkipped(f"Remote asset is not ready (HTTP {response.status})")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateSkipped("Remote asset is not published yet") from exc
        raise


def download_file(
    url: str,
    destination: Path,
    expected_sha256: str = "",
    expected_size: int | None = None,
    check_head: bool = True,
) -> str:
    """Download to a sibling temporary file and atomically install it."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise UpdateError("Updates require an HTTPS URL")
    if expected_sha256 and not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
        raise UpdateError("Invalid SHA-256 in update manifest")
    if expected_size is not None and (not isinstance(expected_size, int) or expected_size <= 0):
        raise UpdateError("Invalid size in update manifest")
    if check_head:
        _check_remote_file(url)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".part", dir=destination.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "GEM-Updater/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)
        if temporary.stat().st_size == 0:
            raise UpdateError("Downloaded file is empty")
        if expected_size is not None and temporary.stat().st_size != expected_size:
            raise UpdateError(f"Size mismatch for {destination.name}")
        digest = sha256_file(temporary)
        if expected_sha256 and not hmac.compare_digest(digest.lower(), expected_sha256.lower()):
            raise UpdateError(f"SHA-256 mismatch for {destination.name}: {digest}")
        os.replace(temporary, destination)
        return digest
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateSkipped("Remote asset disappeared during download") from exc
        raise UpdateError(f"Download failed for {destination.name}: {exc}") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Download failed for {destination.name}: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)


def iter_update_entries(manifest: dict):
    """Yield (name, entry) pairs, explicitly excluding the stable updater."""
    for name in STANDARD_COMPONENTS:
        entry = manifest.get(name)
        if isinstance(entry, dict) and entry.get("url"):
            yield name, entry
    components = manifest.get("components", {})
    if isinstance(components, dict):
        for name, entry in components.items():
            if str(name).lower() in UPDATER_NAMES:
                continue
            if isinstance(entry, dict) and entry.get("url"):
                yield str(name), entry
    # A list form is accepted for component packs as well.
    files = manifest.get("files", [])
    if isinstance(files, list):
        for entry in files:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name") or entry.get("path")
            if not name or str(name).lower() in UPDATER_NAMES:
                continue
            if entry.get("url"):
                yield str(name), entry


def update_target(name: str, entry: dict, app_dir: Path, data_dir: Path) -> tuple[Path, str]:
    """Return (target, kind) for a manifest entry.

    kind is file, directory, game-package, or engine-package.  Generic paths
    are always relative to app_dir and can never name the updater executable.
    """
    app_dir = Path(app_dir).resolve()
    data_dir = Path(data_dir).resolve()
    url = str(entry.get("url", "")).lower()
    if name == "engine":
        if url.endswith(".zip"):
            return data_dir / "engine", "engine-package"
        return data_dir / "engine" / "GEM.exe", "file"
    if name == "launcher":
        # GitHub release assets normalize spaces to dots.  Use the dotted
        # canonical name for new installs; the updater can replace a legacy
        # spaced executable during the one-time migration.
        return app_dir / LAUNCHER_EXE_NAME, "file"
    if name == "license":
        return app_dir / "License.grp", "file"
    if name == "game":
        if url.endswith(".swf"):
            return data_dir / "game" / "game" / "game.swf", "file"
        return data_dir / "game", "game-package"
    relative = safe_relative_path(entry.get("path") or name)
    if relative.name.lower() in UPDATER_NAMES or relative == Path("GEM Updater.exe"):
        raise UpdateError("The stable updater cannot be updated")
    root = app_dir.resolve()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise UpdateError("Update path escapes the installation directory") from None
    if candidate == Path(__file__).resolve():
        raise UpdateError("The stable updater cannot be updated")
    return candidate, "file"


def _component_state(state: dict, name: str) -> dict:
    components = state.get("components")
    if isinstance(components, dict) and isinstance(components.get(name), dict):
        return components[name]
    return {}


def _local_version(state: dict, name: str) -> str:
    component = _component_state(state, name)
    if component.get("version") is not None:
        return str(component["version"])
    legacy = {"engine": "engine_version", "game": "game_version"}.get(name)
    if legacy and state.get(legacy) is not None:
        return str(state[legacy])
    if name == "launcher":
        return str(state.get("launcher_version", LAUNCHER_VERSION))
    return "0.0.0"


def _file_matches(path: Path, entry: dict, name: str) -> bool:
    if not path.is_file():
        return False
    expected_hash = entry.get("sha256")
    if expected_hash:
        try:
            if not hmac.compare_digest(sha256_file(path).lower(), str(expected_hash).lower()):
                return False
        except OSError:
            return False
    expected_size = entry.get("size")
    if isinstance(expected_size, int):
        try:
            if path.stat().st_size != expected_size:
                return False
        except OSError:
            return False
    if name == "license":
        try:
            from engine import pc_license
        except ImportError:
            import sys
            root = Path(__file__).resolve().parent
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            from engine import pc_license
        if not pc_license.verify_license(path, expected_size=expected_size or pc_license.LICENSE_SIZE):
            return False
    return True


def _installed_matches(name: str, target: Path, kind: str, entry: dict, state: dict) -> bool:
    component = _component_state(state, name)
    if kind == "file":
        return _file_matches(target, entry, name)
    if name == "game":
        # The original package is not necessarily retained after extraction.
        # Compare the recorded package hash with this exact manifest entry;
        # a valid SWF alone must not hide a tampered or older installation.
        expected = str(entry.get("sha256", "")).lower()
        recorded = str(component.get("sha256", "")).lower()
        payload = component.get("payload_sha256")
        game_swf = data_game_swf(target)
        payload_matches = bool(
            payload and valid_swf(game_swf)
            and hmac.compare_digest(sha256_file(game_swf).lower(), str(payload).lower())
        )
        return bool(expected and recorded and hmac.compare_digest(recorded, expected)) and payload_matches
    if name == "engine":
        candidates = [target / "GEM.exe", target / "ruffle.exe"] if target.is_dir() else [target]
        expected = str(entry.get("sha256", "")).lower()
        recorded = str(component.get("sha256", "")).lower()
        hashes_match = bool(expected and recorded and hmac.compare_digest(recorded, expected))
        payload = component.get("payload_sha256")
        payload_matches = False
        if payload:
            for candidate in candidates:
                if candidate.is_file() and hmac.compare_digest(sha256_file(candidate).lower(), str(payload).lower()):
                    payload_matches = True
                    break
        return any(candidate.is_file() and candidate.stat().st_size > 0 for candidate in candidates) and hashes_match and payload_matches
    return target.exists()


def data_game_swf(game_dir: Path) -> Path:
    return Path(game_dir) / "game" / "game.swf"


def find_pending_updates(manifest: dict, app_dir: Path, data_dir: Path, state: dict) -> list[dict]:
    """Return a deterministic plan of components that must be installed."""
    pending: list[dict] = []
    for name, entry in iter_update_entries(manifest):
        if str(name).lower() in UPDATER_NAMES:
            continue
        target, kind = update_target(name, entry, Path(app_dir), Path(data_dir))
        remote_version = str(entry.get("version", "0.0.0"))
        current_version = _local_version(state, name)
        matches = _installed_matches(name, target, kind, entry, state)
        newer = is_newer(remote_version, current_version)
        missing = not target.exists()
        # A missing required component is always repaired, even if its version
        # number is old.  A different hash is also repaired rather than trusted
        # solely because the version string matches.
        if newer or missing or not matches:
            pending.append({
                "name": name,
                "entry": entry,
                "target": target,
                "kind": kind,
                "reason": "newer" if newer else ("missing" if missing else "changed"),
            })
    return pending


def record_installed(state: dict, name: str, entry: dict, payload_sha256: str | None = None) -> None:
    components = state.setdefault("components", {})
    if not isinstance(components, dict):
        components = {}
        state["components"] = components
    metadata = {
        "version": str(entry.get("version", "0.0.0")),
        "sha256": str(entry.get("sha256", "")).lower(),
    }
    if payload_sha256:
        metadata["payload_sha256"] = str(payload_sha256).lower()
    components[name] = metadata
    if name == "engine":
        state["engine_version"] = str(entry.get("version", "0.0.0"))
    elif name == "game":
        state["game_version"] = str(entry.get("version", "0.0.0"))
    elif name == "launcher":
        state["launcher_version"] = str(entry.get("version", "0.0.0"))


def save_state(state: dict, data_dir: Path) -> None:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    state_file = data_dir / "state.json"
    descriptor, temporary_name = tempfile.mkstemp(prefix=state_file.name + ".", suffix=".tmp", dir=data_dir)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(state, stream, indent=2, ensure_ascii=False)
        os.replace(temporary, state_file)
    finally:
        temporary.unlink(missing_ok=True)


def load_state(data_dir: Path) -> dict:
    try:
        value = json.loads((Path(data_dir) / "state.json").read_text(encoding="utf-8"))
        if isinstance(value, dict):
            return value
    except (OSError, ValueError, TypeError):
        pass
    return {"engine_version": "0.0.0", "game_version": "0.0.0", "auto_launch": True}
