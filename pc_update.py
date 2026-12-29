#!/usr/bin/env python3
"""Shared, standard-library update primitives for Wheely PC programs.

The updater deliberately has no dependency on the launcher GUI.  All package
paths are confined to the installation directory and downloads are hashed
before installation.  A manifest can explicitly request a trusted updater
self-update; generic component paths cannot target updater executables.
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

# The Windows release workflow uploads dist/manifest.json as a release asset.
# "latest" lets clients discover that generated manifest without overwriting the
# published raw template on main.
DEFAULT_MANIFEST_URL = "https://github.com/GrapeGG-developer/wheely2-remaster/releases/latest/download/manifest.json"
LAUNCHER_VERSION = "2.0.0"
UPDATER_VERSION = "2.0.0"
LAUNCHER_EXE_NAME = "Wheely.Remastered.exe"
UPDATER_EXE_NAME = "GEM.Updater.exe"
LEGACY_LAUNCHER_EXE_NAME = "Wheely Remastered.exe"
LEGACY_UPDATER_EXE_NAME = "GEM Updater.exe"
STANDARD_COMPONENTS = ("engine", "game", "launcher", "license")
# Generic components may never use these names as a target.  The explicit
# top-level updater entry is handled separately and always resolves to the
# canonical GEM.Updater.exe name.
UPDATER_NAMES = {"updater", "gem updater.exe", "gem.updater.exe", "wheely updater.exe"}
UPDATER_EXECUTABLE_NAMES = {"gem updater.exe", "gem.updater.exe", "wheely updater.exe"}
UPDATER_TARGET_NAMES = {"gem.updater.exe"}
WINDOWS_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
}


def _normalized_name(value: object) -> str:
    """Normalize the Windows/URL aliases which could hide an updater name."""
    text = urllib.parse.unquote(str(value)).replace("\\", "/").strip().casefold()
    # Windows ignores trailing dots and spaces in file names.  Normalize every
    # component, not just the complete string, before comparing path parts.
    return "/".join(part.rstrip(" .") for part in text.split("/"))


def _updater_name(value: object) -> bool:
    normalized = _normalized_name(value)
    return normalized.rsplit("/", 1)[-1] in UPDATER_NAMES


def _canonical_updater_name(value: object) -> bool:
    normalized = _normalized_name(value)
    return normalized.rsplit("/", 1)[-1] in UPDATER_TARGET_NAMES


def _updater_executable_artifact_name(value: object) -> bool:
    name = _normalized_name(value).rsplit("/", 1)[-1]
    without_leading_dots = name.lstrip(".")
    return (
        name in UPDATER_EXECUTABLE_NAMES
        or without_leading_dots in UPDATER_EXECUTABLE_NAMES
        or without_leading_dots.startswith("gem.updater.helper-")
        or without_leading_dots.startswith("gem.updater.helper.")
        or without_leading_dots.startswith("gem.updater.exe.backup-")
        or without_leading_dots.startswith("gem.updater.exe.new-")
        or without_leading_dots.startswith("gem.updater.rollback-")
    )


def _updater_artifact_name(value: object) -> bool:
    name = _normalized_name(value).rsplit("/", 1)[-1]
    return name == "updater" or _updater_executable_artifact_name(name)


def _updater_path(value: object) -> bool:
    """Whether a path names an updater component or executable.

    A directory merely named ``updater`` is allowed when its payload is a
    normal document; an updater executable in any path component is not.
    """
    normalized = _normalized_name(value)
    parts = PurePosixPath(normalized).parts
    return bool(parts) and (
        _updater_artifact_name(parts[-1])
        or any(_updater_executable_artifact_name(part) for part in parts[:-1])
    )


def _mentions_updater(name: object, entry: dict) -> bool:
    url_path = urllib.parse.urlparse(str(entry.get("url", ""))).path
    values = [name, entry.get("name"), entry.get("path"), url_path]
    for value in values:
        if value is None:
            continue
        if _updater_path(value):
            return True
    return False


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _paths_overlap(first: Path, second: Path) -> bool:
    """Whether two lexical targets are identical or one contains the other."""
    first_parts = tuple(part.casefold() for part in Path(first).parts)
    second_parts = tuple(part.casefold() for part in Path(second).parts)
    shorter = min(len(first_parts), len(second_parts))
    return first_parts[:shorter] == second_parts[:shorter]


def _confined_path(root: Path, relative: Path) -> Path:
    """Resolve a target without following a symlink or escaping ``root``.

    The lexical path and resolved path must identify the same location.  This
    also rejects a symlinked parent which happens to point back inside root;
    such an alias is not a safe update destination.
    """
    root = Path(root).resolve()
    relative = Path(relative)
    if relative.is_absolute() or ".." in relative.parts or relative == Path("."):
        raise UpdateError(f"Unsafe confined update path: {relative}")
    lexical = root / relative
    resolved = _path_without_aliases(lexical)
    try:
        resolved.relative_to(root)
    except ValueError:
        raise UpdateError(f"Update path escapes the installation directory: {relative}") from None
    if os.path.normcase(str(resolved)) != os.path.normcase(str(lexical)):
        raise UpdateError(f"Update path contains a symbolic link or alias: {relative}")
    return resolved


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


def _validate_windows_path_parts(parts: tuple[str, ...], value: object) -> None:
    for part in parts:
        if part != part.rstrip(" ."):
            raise UpdateError(f"Update path has a Windows trailing-dot/space alias: {value!r}")
        device_name = part.split(".", 1)[0].casefold()
        if device_name in WINDOWS_RESERVED_NAMES:
            raise UpdateError(f"Update path uses a Windows reserved device name: {value!r}")


def safe_relative_path(value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise UpdateError("Update path must be a non-empty string")
    name = value.replace("\\", "/")
    if "\x00" in name:
        raise UpdateError("Update path contains a NUL character")
    pure = PurePosixPath(name)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise UpdateError(f"Unsafe update path: {value!r}")
    if any(":" in part for part in pure.parts) or pure.parts[0] == "":
        raise UpdateError(f"Unsafe update path: {value!r}")
    _validate_windows_path_parts(pure.parts, value)
    return Path(*pure.parts)


def _archive_path(info: zipfile.ZipInfo) -> PurePosixPath:
    name = info.filename.replace("\\", "/")
    if "\x00" in name:
        raise UpdateError("Package path contains a NUL character")
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts:
        raise UpdateError(f"Unsafe path in package: {info.filename!r}")
    if path.parts and (any(":" in part for part in path.parts) or not path.parts[0]):
        raise UpdateError(f"Unsafe path in package: {info.filename!r}")
    _validate_windows_path_parts(path.parts, info.filename)
    if _updater_path(name):
        raise UpdateError(f"Updater executable is not allowed in a generic package: {info.filename!r}")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise UpdateError(f"Symbolic links are not allowed: {info.filename!r}")
    return path


def _path_without_aliases(path: Path) -> Path:
    """Return an absolute path only when no component is a symlink/alias."""
    absolute = Path(os.path.abspath(Path(path)))
    try:
        resolved = absolute.resolve()
    except (OSError, RuntimeError) as exc:
        raise UpdateError(f"Cannot resolve update path: {path}") from exc
    if os.path.normcase(str(resolved)) != os.path.normcase(str(absolute)):
        raise UpdateError(f"Update path contains a symbolic link or alias: {path}")
    for candidate in (absolute, *absolute.parents):
        try:
            if candidate.is_symlink():
                raise UpdateError(f"Update path contains a symbolic link: {path}")
        except OSError as exc:
            raise UpdateError(f"Cannot inspect update path: {path}") from exc
    return absolute


def _package_destination(destination: Path) -> Path:
    """Resolve a package directory without following symlink aliases."""
    absolute = _path_without_aliases(Path(destination))
    if absolute.exists() and not absolute.is_dir():
        raise UpdateError("Package destination is not a directory")
    return absolute


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def extract_zip_safely(archive_path: Path, destination: Path, *, prepare=None, on_committed=None) -> None:
    """Extract a ZIP transactionally, without allowing path traversal.

    ``prepare`` optionally validates or normalizes the temporary directory
    before the destination is touched.  ``on_committed`` runs after the atomic
    directory replacement; if it fails, the previous destination is restored.
    """
    archive_path = Path(archive_path)
    destination = _package_destination(Path(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Recheck after creating parents so a newly introduced symlink alias is
    # rejected before the temporary directory is created.
    destination = _package_destination(destination)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent))
    backup: Path | None = None
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            names: set[str] = set()
            for info in archive.infolist():
                relative = _archive_path(info)
                normalized = "/".join(relative.parts)
                normalized_key = _normalized_name(normalized)
                if normalized_key in names:
                    raise UpdateError(f"Duplicate package entry: {info.filename!r}")
                names.add(normalized_key)
                target = temporary.resolve().joinpath(*relative.parts).resolve()
                if target != temporary.resolve() and temporary.resolve() not in target.parents:
                    raise UpdateError(f"Package entry escapes destination: {info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
        if prepare is not None:
            prepare(temporary)
        replace_started = False
        try:
            if destination.exists():
                backup = destination.with_name(f".{destination.name}.backup-{os.getpid()}")
                if backup.exists() or backup.is_symlink():
                    _remove_path(backup)
                destination.replace(backup)
            replace_started = True
            temporary.replace(destination)
            if on_committed is not None:
                on_committed(destination)
        except Exception:
            if backup is not None and (backup.exists() or backup.is_symlink()):
                # The old destination was moved aside.  Restore it even when
                # the new replace raised after creating a partial destination.
                if destination.exists() or destination.is_symlink():
                    _remove_path(destination)
                backup.replace(destination)
            elif replace_started and not temporary.exists() and (
                destination.exists() or destination.is_symlink()
            ):
                # With no old destination, a post-replace exception (including
                # a committed callback failure) must not leave the new tree.
                _remove_path(destination)
            raise
        if backup is not None and (backup.exists() or backup.is_symlink()):
            try:
                _remove_path(backup)
            except OSError:
                pass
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
    if not isinstance(entry, str):
        raise UpdateError(f"Invalid package entry: {entry!r}")
    # Validate and normalize the manifest path before using it as a payload
    # name.  The actual ZIP member is still read by its exact archived name.
    safe_relative_path(entry)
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
    size = metadata.get("size")
    if size is not None and (
        not isinstance(size, int) or isinstance(size, bool) or size < 0
    ):
        raise UpdateError(f"Invalid size for {entry}")
    if size is not None and len(data) != size:
        raise UpdateError(f"Size mismatch for {entry}")
    expected = metadata.get("sha256")
    if expected is not None:
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
            raise UpdateError(f"Invalid SHA-256 for {entry}")
        if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected.lower()):
            raise UpdateError(f"SHA-256 mismatch for {entry}")


def _verify_all_package_files(archive: zipfile.ZipFile, manifest: dict) -> None:
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise UpdateError("Package manifest has no files table")
    described: set[str] = set()
    for entry in files:
        _verify_package_entry(archive, manifest, entry)
        described.add("/".join(safe_relative_path(entry).parts))
    # Do not silently install unaudited extra files.  Compare normalized paths
    # as well as exact names so backslash/./ aliases cannot bypass the audit.
    archived: set[str] = set()
    for info in archive.infolist():
        if info.is_dir():
            continue
        relative = _archive_path(info)
        archived.add("/".join(relative.parts))
    # The package descriptor itself is metadata, not a payload file.
    archived -= {"manifest.json", "gem.json"}
    if archived != described:
        raise UpdateError("Package contains files missing from its manifest")


def extract_w2r_package(package: Path, destination: Path, *, on_committed=None) -> Path:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _read_package_manifest(archive, "manifest.json")
            if manifest.get("format") != "w2r":
                raise UpdateError("Not a W2R package")
            entry = manifest.get("entry", "game/game.swf")
            if not isinstance(entry, str):
                raise UpdateError("Invalid W2R entry")
            entry_path = safe_relative_path(entry)
            _verify_all_package_files(archive, manifest)
            _verify_package_entry(archive, manifest, entry)
            payload = archive.read(entry)
            if payload[:3] not in (b"FWS", b"CWS", b"ZWS"):
                raise UpdateError("Downloaded W2R entry is not a valid SWF")
    except zipfile.BadZipFile as exc:
        raise UpdateError(f"Damaged W2R package: {package.name}") from exc
    def prepare(temporary: Path) -> None:
        candidate = temporary.joinpath(*entry_path.parts)
        if not valid_swf(candidate):
            raise UpdateError("Downloaded W2R entry is not a valid SWF")

    extract_zip_safely(package, destination, prepare=prepare, on_committed=on_committed)
    result = destination.joinpath(*entry_path.parts)
    if not valid_swf(result):
        raise UpdateError("Downloaded W2R entry is not a valid SWF")
    return result


def extract_flash_package(package: Path, destination: Path, *, on_committed=None) -> tuple[Path, dict]:
    try:
        with zipfile.ZipFile(package, "r") as archive:
            manifest = _read_package_manifest(archive, "gem.json")
            if manifest.get("format") != "flash":
                raise UpdateError("Not a GEM Flash container")
            entry = manifest.get("entry", "core/game.swf")
            if not isinstance(entry, str):
                raise UpdateError("Invalid Flash entry")
            entry_path = safe_relative_path(entry)
            _verify_all_package_files(archive, manifest)
            _verify_package_entry(archive, manifest, entry)
            payload = archive.read(entry)
            if payload[:3] not in (b"FWS", b"CWS", b"ZWS"):
                raise UpdateError("Downloaded Flash entry is not a valid SWF")
    except zipfile.BadZipFile as exc:
        raise UpdateError(f"Damaged Flash container: {package.name}") from exc
    def prepare(temporary: Path) -> None:
        candidate = temporary.joinpath(*entry_path.parts)
        if not valid_swf(candidate):
            raise UpdateError("Downloaded Flash entry is not a valid SWF")

    extract_zip_safely(package, destination, prepare=prepare, on_committed=on_committed)
    result = destination.joinpath(*entry_path.parts)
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


def _check_response_https(response) -> None:
    geturl = getattr(response, "geturl", None)
    if not callable(geturl):
        return
    final_url = geturl()
    if not isinstance(final_url, str) or urllib.parse.urlparse(final_url).scheme.lower() != "https":
        raise UpdateError("Update downloads require HTTPS after redirects")


def fetch_manifest(url: str = DEFAULT_MANIFEST_URL, timeout: float = 15) -> dict:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        raise UpdateError("Update manifests require HTTPS")
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "Cache-Control": "no-cache", "User-Agent": "GEM-Updater/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            _check_response_https(response)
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
            _check_response_https(response)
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
    if parsed.scheme.lower() != "https":
        raise UpdateError("Updates require an HTTPS URL")
    if expected_sha256 and not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
        raise UpdateError("Invalid SHA-256 in update manifest")
    if expected_size is not None and (
        not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size <= 0
    ):
        raise UpdateError("Invalid size in update manifest")
    if check_head:
        _check_remote_file(url)
    destination = _path_without_aliases(Path(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination = _path_without_aliases(destination)
    descriptor, temporary_name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".part", dir=destination.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "GEM-Updater/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            _check_response_https(response)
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
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def iter_update_entries(manifest: dict):
    """Yield entries without letting generic metadata grant updater trust.

    Only the top-level ``updater`` object can request an updater replacement.
    It is informational when ``self_update`` is false (as in the published
    stable manifest); otherwise its presence with a URL is the explicit opt-in.
    A generic ``components`` or ``files`` entry which targets an updater is
    an error: silently skipping it would hide a malformed or hostile manifest.
    """
    if not isinstance(manifest, dict):
        raise UpdateError("Update manifest must be an object")

    seen: set[str] = set()

    def emit(name: str, entry: dict):
        if not isinstance(entry, dict):
            raise UpdateError(f"Update entry {name!r} must be an object")
        url = entry.get("url")
        if not isinstance(url, str) or urllib.parse.urlparse(url).scheme.lower() != "https":
            raise UpdateError(f"Update entry {name!r} requires an HTTPS URL")
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise UpdateError(f"Update entry {name!r} requires a valid SHA-256")
        size = entry.get("size")
        if size is not None and (
            not isinstance(size, int) or isinstance(size, bool) or size <= 0
        ):
            raise UpdateError(f"Update entry {name!r} has an invalid size")
        key = name.lower()
        if key in seen:
            return
        seen.add(key)
        yield name, entry

    for name in STANDARD_COMPONENTS:
        entry = manifest.get(name)
        if isinstance(entry, dict) and entry.get("url"):
            if _mentions_updater(name, entry):
                raise UpdateError(f"Standard component {name!r} cannot reference the updater")
            yield from emit(name, entry)

    updater = manifest.get("updater")
    if isinstance(updater, dict):
        self_update = updater.get("self_update", True)
        if not isinstance(self_update, bool):
            raise UpdateError("updater.self_update must be a boolean")
        if self_update and not updater.get("url"):
            raise UpdateError("Explicit updater entry requires a URL")
        if self_update and updater.get("url"):
            yield from emit("updater", updater)

    components = manifest.get("components", {})
    if isinstance(components, dict):
        for name, entry in components.items():
            if not isinstance(entry, dict) or not entry.get("url"):
                continue
            if _mentions_updater(name, entry):
                raise UpdateError(f"Generic component {name!r} cannot target the updater")
            yield from emit(str(name), entry)

    files = manifest.get("files", [])
    if isinstance(files, list):
        for entry in files:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name") or entry.get("path")
            if not name or not entry.get("url"):
                continue
            if _mentions_updater(name, entry):
                raise UpdateError(f"Generic file {name!r} cannot target the updater")
            yield from emit(str(name), entry)


def update_target(
    name: str,
    entry: dict,
    app_dir: Path,
    data_dir: Path,
    *,
    trusted_updater: bool = False,
) -> tuple[Path, str]:
    """Return ``(target, kind)`` for a manifest entry.

    ``trusted_updater`` is enabled only by the planner for the actual top-level
    manifest object.  A component-supplied name, path, or URL never grants that
    trust.  The trusted target is always the canonical installation-root
    ``GEM.Updater.exe``, never a legacy or nested lookalike.
    """
    if not isinstance(entry, dict):
        raise UpdateError("Update entry must be an object")
    # Validate the original absolute path before resolving it.  Calling
    # resolve() first would erase the very symlink alias this check must reject.
    app_dir = _path_without_aliases(Path(app_dir).absolute())
    data_dir = _path_without_aliases(Path(data_dir).absolute())
    staging = _path_without_aliases(data_dir / "updates")
    parsed_url = urllib.parse.urlparse(str(entry.get("url", "")))
    url_path = parsed_url.path.lower()
    normalized_name = _normalized_name(name)

    if trusted_updater:
        if normalized_name != "updater":
            raise UpdateError("Only the explicit updater entry can replace the updater")
        if entry.get("self_update", True) is not True:
            raise UpdateError("Self-update is not enabled for this updater entry")
        if parsed_url.scheme.lower() != "https":
            raise UpdateError("Updater downloads require HTTPS")
        relative = safe_relative_path(entry.get("path") or UPDATER_EXE_NAME)
        if (
            relative.parent != Path(".")
            or _normalized_name(relative) != "gem.updater.exe"
            or not _canonical_updater_name(relative)
        ):
            raise UpdateError("Updater entry must name GEM.Updater.exe at the installation root")
        candidate = _confined_path(app_dir, Path(UPDATER_EXE_NAME))
        if candidate.parent != app_dir or not _canonical_updater_name(candidate.name):
            raise UpdateError("Updater path resolves outside the canonical executable location")
        if _is_within(candidate, staging):
            raise UpdateError("Updater target cannot be inside the staging directory")
        return candidate, "file"

    if normalized_name in UPDATER_NAMES or _mentions_updater(name, entry):
        raise UpdateError("Only an explicit top-level updater entry can replace the updater")
    if name == "engine":
        if url_path.endswith(".zip"):
            return _confined_path(data_dir, Path("engine")), "engine-package"
        return _confined_path(data_dir, Path("engine") / "GEM.exe"), "file"
    if name == "launcher":
        # GitHub release assets normalize spaces to dots.  Use the dotted
        # canonical name for new installs; the updater can replace a legacy
        # spaced executable during the one-time migration.
        return _confined_path(app_dir, Path(LAUNCHER_EXE_NAME)), "file"
    if name == "license":
        return _confined_path(app_dir, Path("License.grp")), "file"
    if name == "game":
        if url_path.endswith(".swf"):
            return _confined_path(data_dir, Path("game") / "game" / "game.swf"), "file"
        return _confined_path(data_dir, Path("game")), "game-package"
    relative = safe_relative_path(entry.get("path") or name)
    if _updater_path(relative):
        raise UpdateError("A generic component cannot replace the updater")
    candidate = _confined_path(app_dir, relative)
    if _is_within(candidate, staging):
        raise UpdateError("A generic component cannot target the updater staging directory")
    # Also inspect the resolved name: a symlink inside app_dir must not turn a
    # benign-looking generic path into an updater replacement.
    if _updater_artifact_name(candidate.name) or candidate == Path(__file__).resolve():
        raise UpdateError("A generic component cannot replace the updater")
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
    if name == "updater":
        return str(state.get("updater_version", "0.0.0"))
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


def engine_payload_candidates(target: Path) -> list[Path]:
    """Return engine executables in the same deterministic order everywhere.

    Top-level canonical names win; nested or case-variant archives are ordered
    by their relative path afterwards.  The updater uses this both when it
    records a payload hash and when it decides whether an install is current.
    """
    target = _path_without_aliases(Path(target))
    if target.is_file():
        return [target]
    if not target.is_dir():
        return []

    def nonempty(candidate: Path) -> bool:
        try:
            candidate = _path_without_aliases(candidate)
            return candidate.is_file() and candidate.stat().st_size > 0
        except (OSError, UpdateError):
            return False

    exact = [target / "GEM.exe", target / "ruffle.exe"]
    candidates = [candidate for candidate in exact if nonempty(candidate)]
    recursive = sorted(
        (
            candidate for candidate in target.rglob("*")
            if nonempty(candidate) and candidate.name.casefold() in {"gem.exe", "ruffle.exe"}
        ),
        key=lambda candidate: (
            candidate.parent != target,
            0 if candidate.name.casefold() == "gem.exe" else 1,
            str(candidate.relative_to(target)).casefold(),
        ),
    )
    for candidate in recursive:
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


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
        candidates = engine_payload_candidates(target)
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
    seen_targets: dict[str, Path] = {}
    for name, entry in iter_update_entries(manifest):
        # Identity, rather than a component-supplied name, is the trust
        # decision: only the top-level object can authorize self-update.
        trusted_updater = name == "updater" and entry is manifest.get("updater")
        target, kind = update_target(
            name, entry, Path(app_dir), Path(data_dir), trusted_updater=trusted_updater,
        )
        target_key = os.path.normcase(str(target)).casefold()
        if target_key in seen_targets:
            raise UpdateError(f"Multiple update entries target the same path: {target}")
        for other_target in seen_targets.values():
            if _paths_overlap(target, other_target):
                raise UpdateError(f"Overlapping update targets: {other_target} and {target}")
        seen_targets[target_key] = target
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
                "trusted_updater": trusted_updater,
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
    elif name == "updater":
        state["updater_version"] = str(entry.get("version", "0.0.0"))


def save_state(state: dict, data_dir: Path) -> None:
    data_dir = _path_without_aliases(Path(data_dir))
    data_dir.mkdir(parents=True, exist_ok=True)
    data_dir = _path_without_aliases(data_dir)
    state_file = _path_without_aliases(data_dir / "state.json")
    descriptor, temporary_name = tempfile.mkstemp(prefix=state_file.name + ".", suffix=".tmp", dir=data_dir)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(state, stream, indent=2, ensure_ascii=False)
        os.replace(temporary, state_file)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def load_state(data_dir: Path) -> dict:
    try:
        data_dir = _path_without_aliases(Path(data_dir))
        state_file = _path_without_aliases(data_dir / "state.json")
        value = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(value, dict):
            return value
    except (OSError, ValueError, TypeError, UpdateError):
        pass
    return {"engine_version": "0.0.0", "game_version": "0.0.0", "auto_launch": True}
