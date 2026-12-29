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


def load_module(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


gem = load_module("gem_under_test", "engine/gem.py")
launcher = load_module("launcher_under_test", "launcher/launcher.py")
swf_mod = load_module("swf_mod_under_test", "tools/swf_mod.py")
pack_w2r = load_module("pack_w2r_under_test", "tools/pack_w2r.py")
flash_converter = load_module("flash_converter_under_test", "tools/swf_to_flash.py")
pc_license = load_module("pc_license_under_test", "engine/pc_license.py")
pc_update = load_module("pc_update_under_test", "pc_update.py")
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
    def test_w2r_round_trip_verifies_payload(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.swf"
            package = root / "game.w2r"
            source.write_bytes(synthetic_swf())
            pack_w2r.pack(source, package, "1.0.0", "1.0.0", 35)
            destination = root / "unpacked"
            entry = gem.unpack_w2r(package, destination)
            self.assertEqual(entry.read_bytes(), source.read_bytes())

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

    def test_damaged_w2r_does_not_replace_current_game(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "bad.w2r"
            package.write_bytes(b"not a zip")
            destination = root / "game"
            destination.mkdir()
            (destination / "keep.txt").write_text("keep", encoding="utf-8")
            with self.assertRaises(gem.GemError):
                gem.unpack_w2r(package, destination)
            self.assertTrue((destination / "keep.txt").exists())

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
            package = root / "bad.w2r"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"format": "w2r", "entry": "game/game.swf", "files": []}))
                archive.writestr("game/game.swf", synthetic_swf())
            with self.assertRaises(gem.GemError):
                gem.unpack_w2r(package, root / "unpacked")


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
    def test_updater_is_excluded_from_manifest_entries(self) -> None:
        manifest = {
            "updater": {"url": "https://example.invalid/GEM%20Updater.exe"},
            "components": {
                "GEM Updater.exe": {"url": "https://example.invalid/updater", "path": "GEM Updater.exe"},
                "GEM.Updater.exe": {"url": "https://example.invalid/updater", "path": "GEM.Updater.exe"},
                "assets/readme.txt": {"url": "https://example.invalid/readme", "path": "assets/readme.txt"},
            },
        }
        self.assertEqual([name for name, _ in pc_update.iter_update_entries(manifest)], ["assets/readme.txt"])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for updater_name in ("GEM Updater.exe", "GEM.Updater.exe"):
                with self.subTest(updater_name=updater_name), self.assertRaises(pc_update.UpdateError):
                    pc_update.update_target("asset", {"url": "https://example.invalid/x", "path": updater_name}, root, root / "runtime")

    def test_release_asset_names_use_github_dotted_names(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target, kind = pc_update.update_target("launcher", {"url": "https://example.invalid/launcher.exe"}, root, root / "runtime")
            self.assertEqual(target, root.resolve() / pc_update.LAUNCHER_EXE_NAME)
            self.assertEqual(target.name, "Wheely.Remastered.exe")
            self.assertEqual(kind, "file")
            self.assertEqual(pc_update.UPDATER_EXE_NAME, "GEM.Updater.exe")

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

    def test_game_package_payload_tampering_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "runtime"
            game_swf = data / "game" / "game" / "game.swf"
            game_swf.parent.mkdir(parents=True)
            game_swf.write_bytes(synthetic_swf())
            package_hash = hashlib.sha256(b"package").hexdigest()
            payload_hash = hashlib.sha256(game_swf.read_bytes()).hexdigest()
            entry = {"version": "1.0.0", "url": "https://example.invalid/game.w2r", "sha256": package_hash}
            state = {"game_version": "1.0.0"}
            pc_update.record_installed(state, "game", entry, payload_sha256=payload_hash)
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
