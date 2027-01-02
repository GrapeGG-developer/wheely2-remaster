from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import struct
import subprocess
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TEST_HASH = "0" * 64


def load_module(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


gem = load_module("gem_under_test", "engine/gem.py")
launcher = load_module("launcher_under_test", "launcher/launcher.py")
swf_mod = load_module("swf_mod_under_test", "tools/swf_mod.py")
flash_converter = load_module("flash_converter_under_test", "tools/swf_to_flash.py")
pc_license = load_module("pc_license_under_test", "engine/pc_license.py")
pc_update = load_module("pc_update_under_test", "pc_update.py")
release_prep = load_module("release_prep_under_test", "tools/prepare_pc_release.py")
updater_mod = load_module("updater_under_test", "updater/updater.py")


def synthetic_swf(signature: bytes = b"FWS", body: bytes | None = None) -> bytes:
    if body is None:
        # RECT with one-bit coordinates, 35 FPS, one frame.
        body = bytes((0x08, 0x00, 0x00, 0x23, 0x01, 0x00))
    header = signature + bytes((15,)) + struct.pack("<I", 8 + len(body))
    return header + (zlib.compress(body) if signature == b"CWS" else body)


class LicenseTests(unittest.TestCase):
    def test_grp_is_exact_size_gs_only_and_authenticated(self) -> None:
        path = ROOT / "License.grp"
        data = path.read_bytes()
        self.assertEqual(len(data), 47 * 1024 * 1024)
        self.assertEqual(set(data), {ord("g"), ord("s")})
        self.assertTrue(pc_license.verify_license(path))
        self.assertEqual(gem.verify_lfg([ROOT]), path)

    def test_grp_round_trip_and_tampering_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "License.grp"
            pc_license.create_license(path, size=4096, nonce=b"0" * 16)
            data = path.read_bytes()
            self.assertEqual(len(data), 4096)
            self.assertTrue(pc_license.verify_license(path, expected_size=4096))
            self.assertEqual(pc_license.decode_binary(pc_license.encode_binary(b"GEM")), b"GEM")
            changed = bytearray(data)
            changed[100] = ord("g") if changed[100] == ord("s") else ord("s")
            self.assertFalse(pc_license.verify_license_bytes(bytes(changed), expected_size=4096))
            self.assertFalse(pc_license.verify_license_bytes(data[:-2], expected_size=4096))

    def test_legacy_lfg_is_not_a_launch_license(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "LFG.bin").write_bytes((ROOT / "LFG.bin").read_bytes())
            self.assertIsNone(gem.verify_lfg([root]))
            self.assertIsNone(pc_license.find_license([root], expected_size=107))


class PackageTests(unittest.TestCase):
    def test_w2r_game_update_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(pc_update.UpdateError):
                pc_update.update_target(
                    "game", {"url": "https://example.invalid/game.w2r"},
                    root, root / "runtime",
                )

    def test_zip_traversal_is_rejected_without_replacing_existing_files(self) -> None:
        for module, error_type in ((gem, gem.GemError), (launcher, launcher.LauncherError)):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = root / "bad.zip"
                with zipfile.ZipFile(archive, "w") as output:
                    output.writestr("../escape.txt", "bad")
                destination = root / "destination"
                destination.mkdir()
                (destination / "keep.txt").write_text("keep", encoding="utf-8")
                with self.assertRaises(error_type):
                    module.extract_zip_safely(archive, destination)
                self.assertEqual((destination / "keep.txt").read_text(encoding="utf-8"), "keep")
                self.assertFalse((root / "escape.txt").exists())

    def test_zip_updater_paths_duplicates_and_symlink_destination_are_safe(self) -> None:
        for module, error_type in ((gem, gem.GemError), (launcher, launcher.LauncherError)):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = root / "updater.zip"
                with zipfile.ZipFile(archive, "w") as output:
                    output.writestr("nested/GEM.Updater.exe", "bad")
                destination = root / "destination"
                destination.mkdir()
                (destination / "keep.txt").write_text("keep", encoding="utf-8")
                with self.assertRaises(error_type):
                    module.extract_zip_safely(archive, destination)
                self.assertEqual((destination / "keep.txt").read_text(encoding="utf-8"), "keep")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "document.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("updater/readme.txt", "documentation")
            destination = root / "destination"
            pc_update.extract_zip_safely(archive, destination)
            self.assertEqual((destination / "updater" / "readme.txt").read_text(encoding="utf-8"), "documentation")

            duplicate = root / "duplicate.zip"
            with zipfile.ZipFile(duplicate, "w") as output:
                output.writestr("Asset.txt", "one")
                output.writestr("asset.txt", "two")
            with self.assertRaises(pc_update.UpdateError):
                pc_update.extract_zip_safely(duplicate, root / "duplicate-destination")

            outside = root / "outside"
            outside.mkdir()
            (outside / "keep.txt").write_text("keep", encoding="utf-8")
            link = root / "linked-destination"
            link.symlink_to(outside, target_is_directory=True)
            with self.assertRaises(pc_update.UpdateError):
                pc_update.extract_zip_safely(archive, link)
            self.assertEqual((outside / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_zip_replace_failure_restores_previous_destination(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "valid.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("new.txt", "new")
            destination = root / "destination"
            destination.mkdir()
            (destination / "keep.txt").write_text("old", encoding="utf-8")
            real_replace = os.replace
            calls = 0

            def replace_then_fail(source, target):
                nonlocal calls
                calls += 1
                real_replace(source, target)
                if calls == 2:
                    raise OSError("simulated post-replace failure")

            with mock.patch.object(pc_update.os, "replace", side_effect=replace_then_fail):
                with self.assertRaises(pc_update.UpdateError):
                    pc_update.extract_zip_safely(archive, destination)
            self.assertEqual((destination / "keep.txt").read_text(encoding="utf-8"), "old")
            self.assertFalse((destination / "new.txt").exists())

    def test_zip_commit_callback_failure_restores_destination(self) -> None:
        for existing in (False, True):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = root / "valid.zip"
                with zipfile.ZipFile(archive, "w") as output:
                    output.writestr("new.txt", "new")
                destination = root / "destination"
                if existing:
                    destination.mkdir()
                    (destination / "keep.txt").write_text("old", encoding="utf-8")

                def fail_commit(_: Path) -> None:
                    raise pc_update.UpdateError("state commit failed")

                with self.assertRaises(pc_update.UpdateError):
                    pc_update.extract_zip_safely(archive, destination, on_committed=fail_commit)
                if existing:
                    self.assertEqual((destination / "keep.txt").read_text(encoding="utf-8"), "old")
                    self.assertFalse((destination / "new.txt").exists())
                else:
                    self.assertFalse(destination.exists())

    def test_damaged_flash_does_not_replace_current_game(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "bad.flash"
            package.write_bytes(b"not a zip")
            destination = root / "game"
            destination.mkdir()
            (destination / "keep.txt").write_text("keep", encoding="utf-8")
            with self.assertRaises(gem.GemError):
                gem.unpack_flash(package, destination)
            self.assertTrue((destination / "keep.txt").exists())

    def test_invalid_flash_payload_does_not_replace_current_game(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"not a swf"
            manifest = {
                "format": "flash",
                "entry": "core/game.swf",
                "files": {"core/game.swf": {
                    "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
                }},
            }
            package = root / "invalid-payload.flash"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("gem.json", json.dumps(manifest))
                archive.writestr("core/game.swf", payload)
            destination = root / "game"
            destination.mkdir()
            (destination / "keep.txt").write_text("keep", encoding="utf-8")
            with self.assertRaises(pc_update.UpdateError):
                pc_update.extract_flash_package(package, destination)
            self.assertEqual((destination / "keep.txt").read_text(encoding="utf-8"), "keep")
            self.assertFalse((destination / "core" / "game.swf").exists())

    def test_flash_entry_is_verified_and_unpacked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            swf_data = synthetic_swf()
            package = root / "game.flash"
            manifest = {
                "format": "flash",
                "entry": "core/game.swf",
                "files": {"core/game.swf": {"size": len(swf_data), "sha256": hashlib.sha256(swf_data).hexdigest()}},
            }
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("gem.json", json.dumps(manifest))
                archive.writestr("core/game.swf", swf_data)
            entry, loaded = gem.unpack_flash(package, root / "unpacked")
            self.assertEqual(entry.read_bytes(), swf_data)
            self.assertEqual(loaded["format"], "flash")

    def test_malformed_files_table_is_a_readable_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "bad.flash"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("gem.json", json.dumps({"format": "flash", "entry": "core/game.swf", "files": []}))
                archive.writestr("core/game.swf", synthetic_swf())
            with self.assertRaises(gem.GemError):
                gem.unpack_flash(package, root / "unpacked")


class ReleasePreparationTests(unittest.TestCase):
    def make_assets(self, root: Path) -> tuple[Path, Path, dict]:
        dist = root / "dist"
        dist.mkdir()
        for name, data in {
            "GEM.exe": b"new engine",
            "Wheely.Remastered.exe": b"new launcher",
            "GEM.Updater.exe": b"new updater",
            "FLASH_FORMAT.md": b"flash docs",
        }.items():
            (dist / name).write_bytes(data)
        license_path = root / "License.grp"
        license_path.write_bytes(b"test license")
        template = json.loads((ROOT / "updater" / "manifest.json").read_text(encoding="utf-8"))
        return dist, license_path, template

    def test_manifest_uses_actual_updater_hash_and_explicit_game_choice(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dist, license_path, template = self.make_assets(root)
            original = json.loads(json.dumps(template))
            manifest = release_prep.generate_manifest(
                template, dist, license_path, "v2.0.0",
                allow_published_game=True, enable_self_update=True,
                updated_at="2026-01-01T00:00:00Z",
            )
            self.assertEqual(manifest["updater"]["sha256"], hashlib.sha256(b"new updater").hexdigest())
            self.assertNotEqual(manifest["updater"]["sha256"], template["updater"]["sha256"])
            self.assertEqual(manifest["updater"]["size"], len(b"new updater"))
            self.assertTrue(manifest["updater"]["url"].endswith("/v2.0.0/GEM.Updater.exe"))
            self.assertTrue(manifest["updater"]["self_update"])
            self.assertEqual(manifest["game"], template["game"])
            self.assertEqual(template, original)
            with self.assertRaises(release_prep.ReleasePreparationError):
                release_prep.generate_manifest(template, dist, license_path, "v2.0.0")

    def test_manifest_hashes_a_real_game_swf(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dist, license_path, template = self.make_assets(root)
            package = dist / "wheely-21-full-mod.swf"
            package.write_bytes(synthetic_swf())
            manifest = release_prep.generate_manifest(
                template, dist, license_path, "v2.0.0", game_swf=package,
                updated_at="2026-01-01T00:00:00Z",
            )
            self.assertEqual(manifest["game"]["version"], "2.0.0")
            self.assertEqual(manifest["game"]["format"], "swf")
            self.assertEqual(manifest["game"]["sha256"], hashlib.sha256(package.read_bytes()).hexdigest())
            self.assertTrue(manifest["game"]["url"].endswith("/v2.0.0/wheely-21-full-mod.swf"))


class SwfTests(unittest.TestCase):
    def test_fws_stays_fws_and_fps_is_written_as_fixed_point(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.swf"
            output = root / "output.swf"
            source.write_bytes(synthetic_swf(b"FWS"))
            result = swf_mod.transform_swf(source, output, fps=60)
            self.assertEqual(result["replaced"], 0)
            data = output.read_bytes()
            self.assertEqual(data[:3], b"FWS")
            body = data[8:]
            self.assertEqual(body[2:4], bytes((0, 60)))
            self.assertEqual(struct.unpack("<I", data[4:8])[0], len(data))

    def test_cws_round_trip_and_equal_length_replacement(self) -> None:
        old = b"http://core.mochibot.com/my/core.swf"
        new = b"about:blank#mochibot_removed_by_gem!"
        self.assertEqual(len(old), len(new))
        body = bytes((0x08, 0x00, 0x00, 0x23, 0x01, 0x00)) + old
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.swf"
            output = root / "output.swf"
            source.write_bytes(synthetic_swf(b"CWS", body))
            result = swf_mod.transform_swf(
                source,
                output,
                replacements=[{"from": old.decode(), "to": new.decode()}],
            )
            self.assertEqual(result["replaced"], 1)
            data = output.read_bytes()
            self.assertEqual(data[:3], b"CWS")
            self.assertIn(new, zlib.decompress(data[8:]))

    def test_flash_converter_defaults_to_native_timing_and_auto_backend(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.swf"
            output = root / "output.flash"
            source.write_bytes(synthetic_swf())
            flash_converter.convert(source, output, "Test", "1.0.0", 35, 640, 480)
            with zipfile.ZipFile(output) as archive:
                manifest = json.loads(archive.read("gem.json"))
            self.assertEqual(manifest["display"]["fps"], 35)
            self.assertEqual(manifest["display"]["render_target_fps"], 60)
            self.assertEqual(manifest["display"]["backend"], "auto")

    def test_unequal_replacement_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.swf"
            source.write_bytes(synthetic_swf())
            with self.assertRaises(swf_mod.SwfError):
                swf_mod.transform_swf(
                    source,
                    root / "output.swf",
                    replacements=[{"from": "a", "to": "long"}],
                )


class LaunchTests(unittest.TestCase):
    def test_windows_graphics_failure_falls_back_to_gl(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            game = root / "game.swf"
            game.write_bytes(synthetic_swf())
            core = root / "gem_core.exe"
            core.write_bytes(b"fake core")
            calls = []

            def fake_run(command, **kwargs):
                calls.append(command)
                if len(calls) == 1:
                    return subprocess.CompletedProcess(command, 1, stdout="no compatible graphics device was found supporting Vulkan")
                return subprocess.CompletedProcess(command, 0, stdout="")

            with (
                mock.patch.object(gem, "app_dir", return_value=root),
                mock.patch.object(gem, "verify_lfg", return_value=ROOT / "License.grp"),
                mock.patch.object(gem, "find_core", return_value=core),
                mock.patch.object(gem.platform, "system", return_value="Windows"),
                mock.patch.object(gem.subprocess, "run", side_effect=fake_run),
            ):
                self.assertEqual(gem.main([str(game)]), 0)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][2], "dx12")
            self.assertEqual(calls[1][2], "gl")

    def test_flash_mode_passes_display_but_not_timeline_override(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            swf_data = synthetic_swf()
            package = root / "game.flash"
            manifest = {
                "format": "flash",
                "entry": "core/game.swf",
                "display": {"width": 640, "height": 480, "fps": 60},
                "files": {"core/game.swf": {"size": len(swf_data), "sha256": hashlib.sha256(swf_data).hexdigest()}},
            }
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("gem.json", json.dumps(manifest))
                archive.writestr("core/game.swf", swf_data)
            core = root / "gem_core.exe"
            core.write_bytes(b"fake core")
            calls = []

            def fake_run(command, **kwargs):
                calls.append(command)
                return subprocess.CompletedProcess(command, 0, stdout="")

            with (
                mock.patch.object(gem, "app_dir", return_value=root),
                mock.patch.object(gem, "verify_lfg", return_value=ROOT / "License.grp"),
                mock.patch.object(gem, "find_core", return_value=core),
                mock.patch.object(gem.platform, "system", return_value="Windows"),
                mock.patch.object(gem.subprocess, "run", side_effect=fake_run),
            ):
                self.assertEqual(gem.main([str(package), "--mode", "flash_ultra"]), 0)
            self.assertIn("--width", calls[0])
            self.assertIn("--height", calls[0])
            self.assertNotIn("--frame-rate", calls[0])

    def test_invalid_swf_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bad.swf"
            path.write_bytes(b"NOPE")
            with self.assertRaises(gem.GemError):
                gem.validate_swf(path)

    def test_missing_grp_blocks_core_even_with_legacy_lfg(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            game = root / "game.swf"
            game.write_bytes(synthetic_swf())
            (root / "LFG.bin").write_bytes((ROOT / "LFG.bin").read_bytes())
            with (
                mock.patch.object(gem, "app_dir", return_value=root),
                mock.patch.object(gem.subprocess, "run") as run,
            ):
                self.assertEqual(gem.main([str(game)]), 3)
            run.assert_not_called()

    def test_windows_core_creation_requests_no_console(self) -> None:
        with (
            mock.patch.object(gem.os, "name", "nt"),
            mock.patch.object(gem.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
        ):
            self.assertEqual(gem.windows_no_console_kwargs(), {"creationflags": 0x08000000})

    def test_runtime_engine_uses_installation_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = root / "runtime" / "engine" / "GEM.exe"
            with (
                mock.patch.object(gem.sys, "frozen", True, create=True),
                mock.patch.object(gem.sys, "executable", str(executable)),
            ):
                self.assertEqual(gem.app_dir(), root.resolve())


class FlashSelectionTests(unittest.TestCase):
    def test_existing_flash_is_reused_only_when_embedded_swf_matches(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            selected = root / "selected.swf"
            selected.write_bytes(synthetic_swf(body=b"current game"))
            package = root / "wheely2.flash"

            app = object.__new__(launcher.LauncherApp)
            app.swf_path = selected
            app.log = mock.Mock()
            with (
                mock.patch.object(launcher, "DATA_DIR", root / "runtime"),
                mock.patch.object(launcher, "APP_DIR", root),
            ):
                installed = app.ensure_flash_package()
                self.assertEqual(installed, root / "runtime" / "game" / "wheely2.flash")
                self.assertTrue(launcher.flash_package_matches_swf(installed, selected))

                # A valid old container must not outlive the updated SWF.
                selected.write_bytes(synthetic_swf(body=b"new game"))
                rebuilt = app.ensure_flash_package()
                self.assertTrue(launcher.flash_package_matches_swf(rebuilt, selected))
                self.assertFalse(launcher.flash_package_matches_swf(rebuilt, root / "missing.swf"))

                # A damaged container is ignored, not trusted by ZIP validity.
                rebuilt.write_bytes(b"damaged")
                repaired = app.ensure_flash_package()
                self.assertTrue(launcher.flash_package_matches_swf(repaired, selected))


class LaunchGuardTests(unittest.TestCase):
    def test_pending_update_blocks_process_creation(self) -> None:
        app = object.__new__(launcher.LauncherApp)
        app.update_pending = True
        app.update_check_failed = False
        app.game_process = None
        app.updater_process = None
        app.log = mock.Mock()
        app.set_status = mock.Mock()
        app.refresh_play_state = mock.Mock()
        with mock.patch.object(launcher.subprocess, "Popen") as popen:
            self.assertFalse(app.launch_game())
        popen.assert_not_called()

    def test_invalid_license_blocks_process_creation(self) -> None:
        app = object.__new__(launcher.LauncherApp)
        app.update_pending = False
        app.update_check_failed = False
        app.updater_process = None
        app.game_process = None
        app.check_for_updates = mock.Mock(return_value=True)
        app.license_ok = True
        app.license_path = ROOT / "License.grp"
        app.log = mock.Mock()
        app.set_status = mock.Mock()
        app._license_changed = mock.Mock()
        with (
            mock.patch.object(launcher.pc_license, "verify_license", return_value=False),
            mock.patch.object(launcher.subprocess, "Popen") as popen,
        ):
            self.assertFalse(app.launch_game())
        popen.assert_not_called()


class UpdatePlanTests(unittest.TestCase):
    def test_updater_is_an_explicit_manifest_component(self) -> None:
        updater_entry = {
            "url": "https://example.invalid/GEM.Updater.exe",
            "version": "2.0.0",
            "self_update": True,
            "sha256": TEST_HASH,
        }
        manifest = {
            "updater": updater_entry,
            "components": {
                "assets/readme.txt": {"url": "https://example.invalid/readme", "path": "assets/readme.txt", "sha256": TEST_HASH},
            },
        }
        self.assertEqual([name for name, _ in pc_update.iter_update_entries(manifest)], ["updater", "assets/readme.txt"])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target, kind = pc_update.update_target(
                "updater", updater_entry, root, root / "runtime", trusted_updater=True,
            )
            self.assertEqual(target, root.resolve() / "GEM.Updater.exe")
            self.assertEqual(kind, "file")
            with self.assertRaises(pc_update.UpdateError):
                pc_update.update_target("updater", updater_entry, root, root / "runtime")
            for updater_name in ("GEM Updater.exe", "GEM.Updater.exe", "GEM.Updater.exe ", "GEM%20Updater.exe"):
                with self.subTest(updater_name=updater_name), self.assertRaises(pc_update.UpdateError):
                    pc_update.update_target("asset", {"url": "https://example.invalid/x", "path": updater_name}, root, root / "runtime")
                with self.subTest(updater_name=updater_name), self.assertRaises(pc_update.UpdateError):
                    list(pc_update.iter_update_entries({
                        "components": {updater_name: {"url": "https://example.invalid/x", "path": updater_name}},
                    }))
            with self.assertRaises(pc_update.UpdateError):
                pc_update.update_target("other", updater_entry, root, root / "runtime", trusted_updater=True)
            with self.assertRaises(pc_update.UpdateError):
                list(pc_update.iter_update_entries({
                    "files": [{"name": "asset", "url": "https://example.invalid/x", "path": "GEM.Updater.exe"}],
                }))
            for invalid_path in ("nested/GEM.Updater.exe", "GEM Updater.exe"):
                with self.subTest(invalid_path=invalid_path), self.assertRaises(pc_update.UpdateError):
                    pc_update.update_target(
                        "updater", {**updater_entry, "path": invalid_path},
                        root, root / "runtime", trusted_updater=True,
                    )

    def test_local_pc_version_and_non_executable_updater_directory(self) -> None:
        self.assertEqual(pc_update.LAUNCHER_VERSION, "2.0.0")
        self.assertEqual(pc_update.UPDATER_VERSION, "2.0.0")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target, kind = pc_update.update_target(
                "asset", {"url": "https://example.invalid/readme", "path": "updater/readme.txt"},
                root, root / "runtime",
            )
            self.assertEqual(target, root.resolve() / "updater" / "readme.txt")
            self.assertEqual(kind, "file")
            for unsafe_path in ("runtime/updates/file.txt", "runtime/updates/GEM.Updater.helper-test.exe"):
                with self.subTest(unsafe_path=unsafe_path), self.assertRaises(pc_update.UpdateError):
                    pc_update.update_target(
                        "asset", {"url": "https://example.invalid/x", "path": unsafe_path},
                        root, root / "runtime",
                    )

    def test_update_root_symlink_alias_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            real = root / "real"
            real.mkdir()
            alias = root / "alias"
            alias.symlink_to(real, target_is_directory=True)
            with self.assertRaises(pc_update.UpdateError):
                pc_update.update_target(
                    "asset", {"url": "https://example.invalid/x", "path": "file.txt"},
                    alias, real / "runtime",
                )

    def test_release_asset_names_use_github_dotted_names(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target, kind = pc_update.update_target("launcher", {"url": "https://example.invalid/launcher.exe"}, root, root / "runtime")
            self.assertEqual(target, root.resolve() / pc_update.LAUNCHER_EXE_NAME)
            self.assertEqual(target.name, "Wheely.Remastered.exe")
            self.assertEqual(kind, "file")
            self.assertEqual(pc_update.UPDATER_EXE_NAME, "GEM.Updater.exe")
            self.assertTrue(pc_update.DEFAULT_MANIFEST_URL.startswith("https://"))
            self.assertTrue(pc_update.DEFAULT_MANIFEST_URL.endswith("/releases/latest/download/manifest.json"))

    def test_explicit_updater_plan_carries_trust_only_for_top_level(self) -> None:
        entry = {
            "version": "2.0.0",
            "url": "https://example.invalid/GEM.Updater.exe",
            "self_update": True,
            "sha256": hashlib.sha256(b"new updater").hexdigest(),
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "GEM.Updater.exe").write_bytes(b"old updater")
            plan = pc_update.find_pending_updates({"updater": entry}, root, root / "runtime", {})
            self.assertEqual(len(plan), 1)
            self.assertIs(plan[0]["trusted_updater"], True)
            informational = {**entry, "self_update": False}
            self.assertEqual(pc_update.find_pending_updates({"updater": informational}, root, root / "runtime", {}), [])

    def test_duplicate_update_targets_are_rejected(self) -> None:
        manifest = {
            "components": {
                "first": {"url": "https://example.invalid/one", "path": "same.txt", "sha256": TEST_HASH},
                "second": {"url": "https://example.invalid/two", "path": "./same.txt", "sha256": TEST_HASH},
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(pc_update.UpdateError):
                pc_update.find_pending_updates(manifest, root, root / "runtime", {})

    def test_overlapping_package_and_file_targets_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = {
                "engine": {
                    "version": "2.0.0", "url": "https://example.invalid/engine.zip", "sha256": TEST_HASH,
                },
                "components": {
                    "core": {
                        "version": "2.0.0", "url": "https://example.invalid/GEM.exe",
                        "path": "runtime/engine/GEM.exe", "sha256": TEST_HASH,
                    },
                },
            }
            with self.assertRaises(pc_update.UpdateError):
                pc_update.find_pending_updates(manifest, root, root / "runtime", {})

    def test_pending_plan_detects_newer_and_repairs_changed_hash(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "runtime"
            target = data / "engine" / "GEM.exe"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"new engine")
            digest = hashlib.sha256(b"new engine").hexdigest()
            entry = {"version": "2.0.0", "url": "https://example.invalid/GEM.exe", "sha256": digest}
            state = {"engine_version": "1.0.0"}
            self.assertEqual(pc_update.find_pending_updates({"engine": entry}, root, data, state)[0]["name"], "engine")
            state = {"engine_version": "2.0.0", "components": {"engine": {"version": "2.0.0", "sha256": digest}}}
            self.assertEqual(pc_update.find_pending_updates({"engine": entry}, root, data, state), [])
            target.write_bytes(b"tampered")
            self.assertEqual(pc_update.find_pending_updates({"engine": entry}, root, data, state)[0]["reason"], "changed")

    def test_game_swf_tampering_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "runtime"
            game_swf = data / "game" / "game" / "game.swf"
            game_swf.parent.mkdir(parents=True)
            game_swf.write_bytes(synthetic_swf())
            entry = {
                "version": "1.0.0",
                "url": "https://example.invalid/game.swf",
                "sha256": hashlib.sha256(game_swf.read_bytes()).hexdigest(),
            }
            state = {}
            pc_update.record_installed(state, "game", entry)
            manifest = {"game": entry}
            self.assertEqual(pc_update.find_pending_updates(manifest, root, data, state), [])
            game_swf.write_bytes(synthetic_swf(body=b"different"))
            self.assertEqual(pc_update.find_pending_updates(manifest, root, data, state)[0]["name"], "game")

    def test_updater_requires_a_sha256_before_download(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = updater_mod.UpdateManager(app_dir=root, data_dir=root / "runtime")
            item = {"name": "engine", "entry": {"version": "1.0.0", "url": "https://example.invalid/GEM.exe"}, "kind": "file"}
            with self.assertRaises(updater_mod.pc_update.UpdateError):
                manager._download_and_validate(item)

    def test_manager_refuses_to_replace_its_own_executable_name(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = updater_mod.UpdateManager(app_dir=root, data_dir=root / "runtime")
            for updater_name in ("GEM Updater.exe", "GEM.Updater.exe"):
                with self.subTest(updater_name=updater_name), self.assertRaises(updater_mod.pc_update.UpdateError):
                    manager._assert_not_self(root / updater_name)

    def test_engine_package_is_canonicalized_before_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = updater_mod.UpdateManager(app_dir=root, data_dir=root / "runtime")
            target = root / "runtime" / "engine"
            target.mkdir(parents=True)
            (target / "keep.txt").write_text("old", encoding="utf-8")
            stage = manager.staging / "engine.zip"
            with zipfile.ZipFile(stage, "w") as archive:
                archive.writestr("nested/GEM.exe", b"new engine")
                archive.writestr("nested/readme.txt", b"documentation")
            item = {
                "name": "engine",
                "entry": {"sha256": pc_update.sha256_file(stage)},
                "kind": "engine-package",
                "target": target,
            }
            manager._install_package(stage, item)
            self.assertEqual((target / "GEM.exe").read_bytes(), b"new engine")
            self.assertFalse((target / "nested" / "GEM.exe").exists())
            self.assertEqual((target / "nested" / "readme.txt").read_text(encoding="utf-8"), "documentation")

    def test_engine_package_stage_is_rehashed_before_install(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = updater_mod.UpdateManager(app_dir=root, data_dir=root / "runtime")
            target = root / "runtime" / "engine"
            target.mkdir(parents=True)
            (target / "keep.txt").write_text("old", encoding="utf-8")
            stage = manager.staging / "engine.zip"
            with zipfile.ZipFile(stage, "w") as archive:
                archive.writestr("GEM.exe", b"new engine")
            item = {
                "name": "engine",
                "entry": {"sha256": pc_update.sha256_file(stage)},
                "kind": "engine-package",
                "target": target,
            }
            stage.write_bytes(b"tampered after download")
            with self.assertRaises(updater_mod.pc_update.UpdateError):
                manager._install_package(stage, item)
            self.assertEqual((target / "keep.txt").read_text(encoding="utf-8"), "old")
            self.assertFalse((target / "GEM.exe").exists())

    def test_explicit_self_update_installs_a_staged_executable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = updater_mod.UpdateManager(app_dir=root, data_dir=root / "runtime")
            target = root / "GEM.Updater.exe"
            target.write_bytes(b"old updater")
            stage = manager.staging / "GEM.Updater.exe"
            stage.write_bytes(b"new updater")
            entry = {
                "version": "2.0.0",
                "url": "https://example.invalid/GEM.Updater.exe",
                "self_update": True,
                "sha256": hashlib.sha256(b"new updater").hexdigest(),
            }
            item = {"name": "updater", "target": target, "entry": entry, "trusted_updater": True}
            self.assertFalse(manager._schedule_self_update(stage, item))
            self.assertEqual(target.read_bytes(), b"new updater")
            self.assertFalse(stage.exists())


class SelfUpdateTests(unittest.TestCase):
    def make_job(self, root: Path):
        data = root / "runtime"
        staging = data / "updates"
        staging.mkdir(parents=True)
        target = root / "GEM.Updater.exe"
        target.write_bytes(b"old updater")
        launcher = root / pc_update.LAUNCHER_EXE_NAME
        launcher.write_bytes(b"old launcher")
        stage = staging / "updater.exe"
        stage.write_bytes(b"new updater")
        digest = hashlib.sha256(b"new updater").hexdigest()
        entry = {
            "version": "2.0.0",
            "url": "https://example.invalid/GEM.Updater.exe",
            "self_update": True,
            "sha256": digest,
            "size": len(b"new updater"),
        }
        job = {
            "format": 1,
            "trusted_updater": True,
            "pid": 4242,
            "app_dir": str(root),
            "data_dir": str(data),
            "target": str(target),
            "stage": str(stage),
            "sha256": digest,
            "entry": entry,
            "manifest_url": "https://example.invalid/manifest.json",
            "launcher_pid": 1234,
            "launcher_exe": str(launcher),
            "restart_launcher": True,
            "restart_launcher_after_update": True,
            "headless": True,
        }
        job_path = staging / "self-update-test.json"
        job_path.write_text(json.dumps(job), encoding="utf-8")
        return job_path, job, target, stage

    def write_job(self, path: Path, job: dict) -> None:
        path.write_text(json.dumps(job), encoding="utf-8")

    def test_helper_waits_records_state_and_restarts_new_updater(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job_path, job, target, stage = self.make_job(root)
            with (
                mock.patch.object(updater_mod, "_wait_for_old_updater") as wait,
                mock.patch.object(updater_mod.subprocess, "Popen") as popen,
            ):
                self.assertEqual(updater_mod.run_self_update_job(job_path), 0)
            wait.assert_called_once_with(job["pid"])
            self.assertEqual(target.read_bytes(), b"new updater")
            self.assertFalse(stage.exists())
            self.assertFalse(job_path.exists())
            state = updater_mod.pc_update.load_state(root / "runtime")
            self.assertEqual(state["components"]["updater"]["version"], "2.0.0")
            command = popen.call_args.args[0]
            self.assertEqual(command[0], str(target))
            self.assertIn("--restart-launcher-after-update", command)
            self.assertIn("--launcher-pid", command)
            self.assertIn("--headless", command)

    def test_helper_rolls_back_when_new_updater_cannot_start(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job_path, job, target, stage = self.make_job(root)
            with (
                mock.patch.object(updater_mod, "_wait_for_old_updater"),
                mock.patch.object(updater_mod.subprocess, "Popen", side_effect=OSError("cannot start")),
            ):
                with self.assertRaises(OSError):
                    updater_mod.run_self_update_job(job_path)
            self.assertEqual(target.read_bytes(), b"old updater")
            state = updater_mod.pc_update.load_state(root / "runtime")
            self.assertNotIn("updater", state.get("components", {}))
            self.assertTrue(stage.exists())
            self.assertTrue(job_path.exists())

    def test_helper_rejects_bad_hash_before_wait_or_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job_path, job, target, stage = self.make_job(root)
            stage.write_bytes(b"tampered")
            with (
                mock.patch.object(updater_mod, "_wait_for_old_updater") as wait,
                mock.patch.object(updater_mod.subprocess, "Popen") as popen,
            ):
                with self.assertRaises(updater_mod.pc_update.UpdateError):
                    updater_mod.run_self_update_job(job_path)
            wait.assert_not_called()
            popen.assert_not_called()
            self.assertEqual(target.read_bytes(), b"old updater")

    def test_helper_rejects_untrusted_and_escaping_jobs(self) -> None:
        for mutation in ("untrusted", "target", "stage"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                job_path, job, target, stage = self.make_job(root)
                if mutation == "untrusted":
                    job["trusted_updater"] = False
                elif mutation == "target":
                    job["target"] = str(root / "elsewhere" / "GEM.Updater.exe")
                else:
                    job["stage"] = str(root / "outside-stage.exe")
                self.write_job(job_path, job)
                with mock.patch.object(updater_mod.subprocess, "Popen") as popen:
                    with self.assertRaises(updater_mod.pc_update.UpdateError):
                        updater_mod.run_self_update_job(job_path)
                popen.assert_not_called()
                self.assertEqual(target.read_bytes(), b"old updater")

    def test_atomic_replace_rolls_back_after_replace_raises(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "GEM.Updater.exe"
            target.write_bytes(b"old updater")
            stage = root / "stage.exe"
            stage.write_bytes(b"new updater")
            digest = hashlib.sha256(b"new updater").hexdigest()
            real_replace = os.replace
            calls = 0

            def replace_then_fail(source, destination):
                nonlocal calls
                calls += 1
                real_replace(source, destination)
                if calls == 1:
                    raise OSError("simulated post-replace failure")

            with mock.patch.object(updater_mod.os, "replace", side_effect=replace_then_fail):
                with self.assertRaises(OSError):
                    updater_mod.atomic_replace_file(stage, target, digest, allowed_roots=(root,))
            self.assertEqual(target.read_bytes(), b"old updater")

    def test_helper_recovers_when_replacement_reports_failure_after_install(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job_path, job, target, stage = self.make_job(root)
            real_atomic = updater_mod.atomic_replace_file
            calls = 0

            def replace_then_fail(*args, **kwargs):
                nonlocal calls
                calls += 1
                result = real_atomic(*args, **kwargs)
                if calls == 1:
                    raise updater_mod.pc_update.UpdateError("simulated post-replace failure")
                return result

            with (
                mock.patch.object(updater_mod, "_wait_for_old_updater"),
                mock.patch.object(updater_mod, "atomic_replace_file", side_effect=replace_then_fail),
            ):
                with self.assertRaises(updater_mod.pc_update.UpdateError):
                    updater_mod.run_self_update_job(job_path)
            self.assertEqual(target.read_bytes(), b"old updater")
            self.assertTrue(stage.exists())
            self.assertTrue(job_path.exists())
            self.assertFalse(list((root / "runtime" / "updates").glob("*rollback*")))

    def test_atomic_replace_rolls_back_when_state_callback_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "GEM.Updater.exe"
            target.write_bytes(b"old updater")
            stage = root / "stage.exe"
            stage.write_bytes(b"new updater")
            digest = hashlib.sha256(b"new updater").hexdigest()

            def fail_state_write() -> None:
                raise updater_mod.pc_update.UpdateError("state write failed")

            with self.assertRaises(updater_mod.pc_update.UpdateError):
                updater_mod.atomic_replace_file(
                    stage, target, digest, allowed_roots=(root,), on_installed=fail_state_write,
                )
            self.assertEqual(target.read_bytes(), b"old updater")

    def test_atomic_replace_rejects_symlink_and_outside_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stage = root / "stage.exe"
            stage.write_bytes(b"new updater")
            digest = hashlib.sha256(b"new updater").hexdigest()
            other = root / "other.exe"
            other.write_bytes(b"other")
            target = root / "GEM.Updater.exe"
            target.symlink_to(other)
            with self.assertRaises(updater_mod.pc_update.UpdateError):
                updater_mod.atomic_replace_file(stage, target, digest, allowed_roots=(root,))
            self.assertEqual(other.read_bytes(), b"other")
            outside = root / "outside" / "GEM.Updater.exe"
            outside.parent.mkdir()
            outside.write_bytes(b"outside")
            with self.assertRaises(updater_mod.pc_update.UpdateError):
                updater_mod.atomic_replace_file(stage, outside, digest, allowed_roots=(root / "allowed",))
            self.assertEqual(outside.read_bytes(), b"outside")

    def test_launcher_restart_is_deferred_during_updater_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = updater_mod.UpdateManager(app_dir=root, data_dir=root / "runtime")
            launcher_entry = {"version": "2.0.0", "url": "https://example.invalid/launcher.exe", "sha256": "a" * 64}
            updater_entry = {
                "version": "2.0.0",
                "url": "https://example.invalid/GEM.Updater.exe",
                "self_update": True,
                "sha256": "b" * 64,
            }
            plan = [
                {"name": "launcher", "entry": launcher_entry, "target": root / pc_update.LAUNCHER_EXE_NAME, "kind": "file", "trusted_updater": False},
                {"name": "updater", "entry": updater_entry, "target": root / "GEM.Updater.exe", "kind": "file", "trusted_updater": True},
            ]
            manager.fetch = mock.Mock(return_value={"license": {"url": "https://example.invalid/license"}})
            manager.plan = mock.Mock(return_value=plan)
            manager._download_and_validate = mock.Mock(side_effect=lambda item: root / (item["name"] + ".stage"))
            manager._install_launcher = mock.Mock()
            manager._schedule_self_update = mock.Mock(return_value=True)
            manager._restart_launcher = mock.Mock()
            manager.run()
            manager._restart_launcher.assert_not_called()
            self.assertTrue(manager._schedule_self_update.call_args.kwargs["restart_launcher_after_update"])
            state = updater_mod.pc_update.load_state(root / "runtime")
            self.assertIn("launcher", state["components"])
            self.assertNotIn("updater", state["components"])

    def test_new_updater_can_restart_deferred_launcher(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = updater_mod.UpdateManager(
                app_dir=root, data_dir=root / "runtime", restart_launcher_after_update=True,
            )
            manager.fetch = mock.Mock(return_value={"license": {"url": "https://example.invalid/license"}})
            manager.plan = mock.Mock(return_value=[])
            manager._restart_launcher = mock.Mock()
            self.assertEqual(manager.run(), [])
            manager._restart_launcher.assert_called_once_with()


class LauncherHelperTests(unittest.TestCase):
    def test_versions_are_compared_numerically(self) -> None:
        self.assertTrue(launcher.is_newer("1.10.0", "1.9.9"))
        self.assertFalse(launcher.is_newer("1.4.0", "1.4.0"))
        self.assertFalse(launcher.is_newer("1.3.0", "1.4.0"))

    def test_state_preserves_auto_launch_preference(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                mock.patch.object(launcher, "DATA_DIR", root / "runtime"),
                mock.patch.object(launcher, "STATE_FILE", root / "runtime" / "state.json"),
            ):
                launcher.save_state({"engine_version": "1.6.0", "game_version": "0.2.0", "auto_launch": False})
                self.assertFalse(launcher.load_state()["auto_launch"])

    def test_find_engine_prefers_newest_installed_binary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "runtime"
            app = root / "app"
            old = app / "GEM.exe"
            new = data / "engine" / "GEM.exe"
            old.parent.mkdir(parents=True)
            new.parent.mkdir(parents=True)
            old.write_bytes(b"old")
            new.write_bytes(b"new")
            os.utime(old, (1, 1))
            os.utime(new, (2, 2))
            with (
                mock.patch.object(launcher, "DATA_DIR", data),
                mock.patch.object(launcher, "APP_DIR", app),
            ):
                self.assertEqual(launcher.find_engine(), new)

    def test_flash_container_keeps_native_timeline_rate(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = object.__new__(launcher.LauncherApp)
            app.swf_path = root / "game.swf"
            app.swf_path.write_bytes(synthetic_swf())
            with (
                mock.patch.object(launcher, "APP_DIR", root),
                mock.patch.object(launcher, "DATA_DIR", root / "runtime"),
            ):
                package = app.ensure_flash_package()
            self.assertIsNotNone(package)
            with zipfile.ZipFile(package) as archive:
                manifest = json.loads(archive.read("gem.json"))
            self.assertEqual(manifest["display"]["fps"], 35)
            self.assertEqual(manifest["display"]["render_target_fps"], 60)


if __name__ == "__main__":
    unittest.main()
