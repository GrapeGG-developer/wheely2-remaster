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


def synthetic_swf(signature: bytes = b"FWS", body: bytes | None = None) -> bytes:
    if body is None:
        # RECT with one-bit coordinates, 35 FPS, one frame.
        body = bytes((0x08, 0x00, 0x00, 0x23, 0x01, 0x00))
    header = signature + bytes((15,)) + struct.pack("<I", 8 + len(body))
    return header + (zlib.compress(body) if signature == b"CWS" else body)


class LicenseTests(unittest.TestCase):
    def test_both_pc_entrypoints_accept_valid_v2_license(self) -> None:
        blob = (ROOT / "LFG.bin").read_bytes()
        self.assertTrue(gem.verify_lfg_blob(blob))
        self.assertTrue(launcher.verify_lfg_blob(blob))

    def test_tampering_and_truncation_are_rejected(self) -> None:
        blob = bytearray((ROOT / "LFG.bin").read_bytes())
        blob[-1] ^= 1
        self.assertFalse(gem.verify_lfg_blob(bytes(blob)))
        self.assertFalse(launcher.verify_lfg_blob(bytes(blob)))
        self.assertFalse(gem.verify_lfg_blob(bytes(blob[:-2])))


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
            (root / "LFG.bin").write_bytes((ROOT / "LFG.bin").read_bytes())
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
            (root / "LFG.bin").write_bytes((ROOT / "LFG.bin").read_bytes())
            core = root / "gem_core.exe"
            core.write_bytes(b"fake core")
            calls = []

            def fake_run(command, **kwargs):
                calls.append(command)
                return subprocess.CompletedProcess(command, 0, stdout="")

            with (
                mock.patch.object(gem, "app_dir", return_value=root),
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
