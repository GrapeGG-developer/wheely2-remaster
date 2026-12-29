#!/usr/bin/env python3
"""Generate a PC release manifest from actual built asset files.

The published ``updater/manifest.json`` is only a template.  This tool never
writes it and never copies an old executable hash into a new release.  A game
package is either supplied as a real W2R in ``--dist`` or explicitly retained
with ``--allow-published-game``.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pc_update


class ReleasePreparationError(Exception):
    """A release cannot be prepared safely from the supplied files."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _version_from_tag(tag: str) -> str:
    match = re.fullmatch(r"v(\d+\.\d+\.\d+(?:\.\d+)?)", tag)
    if not match:
        raise ReleasePreparationError(f"Invalid release tag: {tag!r}")
    return match.group(1)


def _repo_from_template(template: dict) -> str:
    for name in ("engine", "launcher", "updater"):
        entry = template.get(name)
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            continue
        path = urllib.parse.urlparse(entry["url"]).path
        marker = "/releases/download/"
        if marker in path:
            repo = path.split(marker, 1)[0].strip("/")
            if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
                return repo
    raise ReleasePreparationError("Cannot determine repository from the manifest template")


def _asset_entry(path: Path, tag: str, version: str, repo: str, *, platform: str | None = None) -> dict:
    path = Path(path)
    if not path.is_file():
        raise ReleasePreparationError(f"Required release asset is missing: {path}")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", path.name):
        raise ReleasePreparationError(f"Unsafe release asset name: {path.name!r}")
    entry = {"version": version}
    if platform is not None:
        entry["platform"] = platform
    entry.update({
        "url": f"https://github.com/{repo}/releases/download/{tag}/{path.name}",
        "sha256": _sha256(path),
        "size": path.stat().st_size,
    })
    if entry["size"] <= 0:
        raise ReleasePreparationError(f"Release asset is empty: {path}")
    return entry


def _published_game_entry(template: dict) -> dict:
    entry = template.get("game")
    if not isinstance(entry, dict):
        raise ReleasePreparationError("The template has no game entry to retain")
    entry = copy.deepcopy(entry)
    url = entry.get("url")
    digest = entry.get("sha256")
    size = entry.get("size")
    if not isinstance(url, str) or urllib.parse.urlparse(url).scheme.lower() != "https":
        raise ReleasePreparationError("Published game entry requires an HTTPS URL")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ReleasePreparationError("Published game entry has an invalid SHA-256")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ReleasePreparationError("Published game entry has an invalid size")
    return entry


def _game_package_entry(package: Path, tag: str, repo: str) -> dict:
    package = Path(package)
    try:
        with zipfile.ZipFile(package, "r") as archive:
            descriptor = json.loads(archive.read("manifest.json").decode("utf-8"))
        if not isinstance(descriptor, dict) or descriptor.get("format") != "w2r":
            raise ReleasePreparationError("Game package is not a W2R package")
        package_version = str(descriptor.get("version", "0.0.0"))
        # Validate every payload hash and the SWF before publishing its hash.
        with tempfile.TemporaryDirectory(prefix="pc-release-game-") as temporary:
            pc_update.extract_w2r_package(package, Path(temporary) / "unpacked")
    except (OSError, KeyError, UnicodeDecodeError, json.JSONDecodeError, zipfile.BadZipFile, pc_update.UpdateError) as exc:
        raise ReleasePreparationError(f"Invalid game package: {package}") from exc
    entry = _asset_entry(package, tag, package_version, repo)
    entry["format"] = "w2r"
    return entry


def generate_manifest(
    template: dict,
    dist: Path,
    license_path: Path,
    tag: str,
    *,
    repo: str | None = None,
    game_package: Path | None = None,
    allow_published_game: bool = False,
    enable_self_update: bool = False,
    updated_at: str | None = None,
) -> dict:
    """Build a new manifest without modifying ``template`` or published files."""
    if not isinstance(template, dict):
        raise ReleasePreparationError("Manifest template must be an object")
    if game_package is not None and allow_published_game:
        raise ReleasePreparationError("Choose either --game-package or --allow-published-game")
    version = _version_from_tag(tag)
    dist = Path(dist)
    repo = repo or _repo_from_template(template)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ReleasePreparationError(f"Invalid repository: {repo!r}")

    if game_package is not None:
        package = Path(game_package)
        if package.parent != dist:
            raise ReleasePreparationError("Game package must already be inside --dist")
        game = _game_package_entry(package, tag, repo)
    elif allow_published_game:
        game = _published_game_entry(template)
    else:
        raise ReleasePreparationError(
            "Provide --game-package with a real W2R or explicitly --allow-published-game"
        )

    components: dict[str, dict] = {}
    old_components = template.get("components", {})
    if not isinstance(old_components, dict):
        raise ReleasePreparationError("Template components must be an object")
    for name, old_entry in old_components.items():
        if not isinstance(old_entry, dict):
            raise ReleasePreparationError(f"Invalid component template: {name}")
        relative = pc_update.safe_relative_path(old_entry.get("path", name))
        if relative.parent != Path("."):
            raise ReleasePreparationError("Release component assets must be at the --dist root")
        entry = _asset_entry(dist / relative, tag, version, repo)
        entry["path"] = "/".join(relative.parts)
        components[str(name)] = entry

    license_entry = _asset_entry(Path(license_path), tag, version, repo)
    license_entry["format"] = "grp-v1"
    updater_entry = _asset_entry(
        dist / pc_update.UPDATER_EXE_NAME, tag, version, repo, platform="windows-x86_64",
    )
    updater_entry["stable"] = True
    updater_entry["self_update"] = bool(enable_self_update)

    if updated_at is None:
        updated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return {
        "channel": template.get("channel", "stable"),
        "updated_at": updated_at,
        "engine": _asset_entry(
            dist / "GEM.exe", tag, version, repo, platform="windows-x86_64",
        ),
        "game": game,
        "launcher": _asset_entry(
            dist / pc_update.LAUNCHER_EXE_NAME, tag, version, repo, platform="windows-x86_64",
        ),
        "license": license_entry,
        "updater": updater_entry,
        "components": components,
        "notes": f"PC {version}: metadata generated from actual built assets",
    }


def write_manifest(manifest: dict, output: Path) -> None:
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=output.name + ".", suffix=".tmp", dir=output.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, output)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="Release tag, for example v2.0.0")
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--license", type=Path, default=Path("License.grp"))
    parser.add_argument("--template", type=Path, default=Path("updater/manifest.json"))
    parser.add_argument("--output", type=Path, default=Path("dist/manifest.json"))
    parser.add_argument("--repo", help="GitHub owner/repository; inferred from the template by default")
    game_group = parser.add_mutually_exclusive_group()
    game_group.add_argument("--game-package", type=Path, help="Real W2R already present in --dist")
    game_group.add_argument("--allow-published-game", action="store_true", help="Explicitly retain the published game entry")
    parser.add_argument("--enable-self-update", action="store_true", help="Explicitly enable updater self-update in the generated manifest")
    args = parser.parse_args(argv)
    try:
        template = json.loads(args.template.read_text(encoding="utf-8"))
        if args.output.resolve() == args.template.resolve():
            raise ReleasePreparationError("Output must not overwrite the manifest template")
        manifest = generate_manifest(
            template,
            args.dist,
            args.license,
            args.tag,
            repo=args.repo,
            game_package=args.game_package,
            allow_published_game=args.allow_published_game,
            enable_self_update=args.enable_self_update,
        )
        write_manifest(manifest, args.output)
    except (OSError, ValueError, ReleasePreparationError, pc_update.UpdateError) as exc:
        parser.exit(1, f"release preparation failed: {exc}\n")
    print(f"Wrote {args.output}")
    print(f"GEM.Updater.exe SHA-256: {manifest['updater']['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
