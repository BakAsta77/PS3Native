"""Regression tests for the 2026-12-26 full-repo audit fixes."""
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "builder"))
sys.path.insert(0, str(ROOT / "tools"))
import guest_build  # noqa: E402
import png_icon  # noqa: E402
import ps3native_app as app  # noqa: E402
import ps3native_builder as builder  # noqa: E402
import spu_overlays  # noqa: E402
import validate_profile  # noqa: E402
from cancel import CancelToken  # noqa: E402


def _record(name: bytes, extent: int, size: int, is_dir: bool) -> bytes:
    length = 33 + len(name) + (0 if len(name) % 2 else 1)
    record = bytearray(length)
    record[0] = length
    record[2:6] = extent.to_bytes(4, "little")
    record[10:14] = size.to_bytes(4, "little")
    record[25] = 2 if is_dir else 0
    record[32] = len(name)
    record[33:33 + len(name)] = name
    return bytes(record)


def _iso(tmp: Path, root_records: bytes, sectors: int = 30) -> Path:
    image = bytearray(sectors * 2048)
    pvd = bytearray(2048)
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[156:190] = _record(b"\x00", 20, 2048, True).ljust(34, b"\x00")
    image[16 * 2048:17 * 2048] = pvd
    image[20 * 2048:20 * 2048 + len(root_records)] = root_records
    iso = tmp / "game.iso"
    iso.write_bytes(image)
    return iso


class IsoAuditTests(unittest.TestCase):
    def test_windows_escape_names_rejected(self):
        for name in (b"..\\EVIL;1", b"C:\\EVIL;1", b"A:B;1",
                     b"\\\\SRV\\X;1", b"CON;1"):
            with tempfile.TemporaryDirectory() as tmp:
                iso = _iso(Path(tmp), _record(name, 24, 3, False))
                with self.assertRaises(ValueError, msg=name):
                    builder.extract_iso(iso, Path(tmp) / "out")

    def test_cyclic_directory_rejected_not_recursion(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Root dir contains a subdir pointing back at the root.
            iso = _iso(Path(tmp), _record(b"LOOP", 20, 2048, True))
            with self.assertRaises(ValueError):
                builder.iso_file_sizes(iso)

    def test_extent_outside_image_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            iso = _iso(Path(tmp), _record(b"BIG.BIN;1", 29, 999999, False))
            with self.assertRaises(ValueError):
                builder.iso_file_sizes(iso)

    def test_same_size_stale_extract_is_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            records = _record(b"DATA.BIN;1", 24, 4, False)
            iso = _iso(tmp_path, records)
            image = bytearray(iso.read_bytes())
            image[24 * 2048:24 * 2048 + 4] = b"GOOD"
            iso.write_bytes(image)
            out = tmp_path / "out"
            out.mkdir()
            (out / "DATA.BIN").write_bytes(b"STAL")  # same size, wrong
            result = builder.extract_iso(iso, out)
            self.assertEqual((out / "DATA.BIN").read_bytes(), b"GOOD")
            self.assertEqual(result["extracted"], 1)
            again = builder.extract_iso(iso, out)
            self.assertEqual(again["skippedVerified"], 1)

    def test_generic_title_id_from_sfo(self):
        # Well-formed SFO for a different title: no BLES00758 anywhere.
        key = b"TITLE_ID\x00"
        value = b"BLUS30356\x00"
        header = b"\x00PSF" + struct.pack("<IIII", 0x101, 36, 36 + len(key), 1)
        entry = struct.pack("<HHIII", 0, 0x0204, len(value), len(value), 0)
        sfo = header + entry + key + value
        self.assertEqual(builder.parse_sfo_title_id(sfo), "BLUS30356")
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "PS3_GAME"
            game.mkdir()
            (game / "PARAM.SFO").write_bytes(sfo)
            self.assertEqual(builder.inspect_title_id(Path(tmp)),
                             "BLUS30356")


class ProfileAuditTests(unittest.TestCase):
    def _profile(self, tmp: Path, **overrides) -> Path:
        profile = {
            "schemaVersion": 1, "titleId": "TEST00000",
            "region": "TEST", "appVersion": "1.00", "format": "disc",
            "executables": [{"path": "PS3_GAME/USRDIR/EBOOT.BIN",
                             "sha256": "0" * 64}],
            "engine": {"abi": 1, "ps3recompCommit": "e85647a"},
            "status": "research",
        }
        profile.update(overrides)
        path = tmp / "p.json"
        path.write_text(json.dumps(profile))
        return path

    def test_bool_is_not_int(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._profile(Path(tmp), schemaVersion=True)
            self.assertTrue(validate_profile.validate(path))
            path = self._profile(
                Path(tmp),
                engine={"abi": True, "ps3recompCommit": "e85647a"})
            self.assertTrue(validate_profile.validate(path))

    def test_traversal_and_bad_sha_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            for exe in ({"path": "../EBOOT.BIN", "sha256": "0" * 64},
                        {"path": "C:\\EBOOT.BIN", "sha256": "0" * 64},
                        {"path": "/abs/EBOOT.BIN", "sha256": "0" * 64},
                        {"path": "EBOOT.BIN", "sha256": "Z" * 64},
                        {"path": "EBOOT.BIN", "sha256": 123}):
                path = self._profile(Path(tmp), executables=[exe])
                self.assertTrue(validate_profile.validate(path), exe)


class PngAuditTests(unittest.TestCase):
    def _png(self, ihdr: bytes, idat: bytes) -> bytes:
        def chunk(kind, payload):
            return (struct.pack(">I", len(payload)) + kind + payload
                    + struct.pack(">I", zlib.crc32(kind + payload)
                                  & 0xFFFFFFFF))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                + chunk(b"IDAT", zlib.compress(idat))
                + chunk(b"IEND", b""))

    def test_huge_dimensions_rejected_before_alloc(self):
        ihdr = struct.pack(">IIBBBBB", 100000, 100000, 8, 2, 0, 0, 0)
        with self.assertRaises(ValueError):
            png_icon.decode_png(self._png(ihdr, b""))

    def test_crc_mismatch_rejected(self):
        good = png_icon.encode_png_rgb(2, 2, bytes(12))
        bad = bytearray(good)
        bad[-13] ^= 0xFF  # inside IDAT payload/CRC area
        with self.assertRaises(ValueError):
            png_icon.decode_png(bytes(bad))

    def test_palette_index_out_of_range(self):
        ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 3, 0, 0, 0)
        def chunk(kind, payload):
            return (struct.pack(">I", len(payload)) + kind + payload
                    + struct.pack(">I", zlib.crc32(kind + payload)
                                  & 0xFFFFFFFF))
        data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                + chunk(b"PLTE", b"\xff\x00\x00")
                + chunk(b"IDAT", zlib.compress(b"\x00\x05"))
                + chunk(b"IEND", b""))
        with self.assertRaises(ValueError):
            png_icon.decode_png(data)


class GuestBuildAuditTests(unittest.TestCase):
    def test_flag_injection_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "a.c"
            src.write_text("int x;")
            for kwargs in ({"opt": "-Xclang"},
                           {"opt": "-o/tmp/evil"},
                           {"min_ios": "17.0 -o/tmp/evil"},
                           {"source_flags": {src: ["-o/tmp/evil"]}},
                           {"source_flags": {src: ["-Xclang"]}}):
                with self.assertRaises(ValueError, msg=kwargs):
                    guest_build.compile_guest(
                        [src], Path(tmp) / "g.dylib", **kwargs)


class SpuOverlayAuditTests(unittest.TestCase):
    def test_title_id_sanitised(self):
        with self.assertRaises(ValueError):
            spu_overlays.empty_registry("X; evil()")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                spu_overlays.lift_overlays(
                    None, Path(tmp) / "e.elf", Path(tmp),
                    Path(tmp) / "lift", "../evil")

    def test_failed_lift_preserves_existing_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            usrdir = base / "USRDIR"
            usrdir.mkdir()
            (usrdir / "x.sdat").write_bytes(b"data")
            lift = base / "lift"
            registry = lift / "spu" / spu_overlays.REGISTRY_NAME
            registry.parent.mkdir(parents=True)
            registry.write_text("/* previous good registry */\n")
            info = spu_overlays.lift_overlays(
                None, base / "missing.elf", usrdir, lift, "TEST00000",
                log=lambda m: None)
            self.assertEqual(info["source"], "preserved-existing")
            self.assertIn("previous good", registry.read_text())

    def test_fingerprint_changes_with_same_size_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            usrdir = base / "USRDIR"
            usrdir.mkdir()
            arc = usrdir / "x.sdat"
            arc.write_bytes(b"AAAA")
            first = spu_overlays.overlay_fingerprint(
                base / "e.elf", usrdir, None)
            arc.write_bytes(b"BBBB")  # same size
            second = spu_overlays.overlay_fingerprint(
                base / "e.elf", usrdir, None)
            self.assertNotEqual(first, second)


class CancelAuditTests(unittest.TestCase):
    def test_registered_foreign_proc_does_not_kill_our_group(self):
        # Proc started outside the token shares our process group;
        # cancelling must terminate it, not signal the whole group
        # (which would kill this test runner / the builder app).
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"])
        token = CancelToken()
        token.register(proc)
        token.cancel()
        proc.wait(timeout=5)
        self.assertIsNotNone(proc.returncode)


class AppAuditTests(unittest.TestCase):
    def test_corrupt_ppm_cache_rerenders(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "pill-x.ppm").write_bytes(b"P6\nNaN NaN\n255\njunk")
            calls = []
            data = app.cached_ppm(
                "pill-x",
                lambda: calls.append(1) or b"P6\n1 1\n255\n\x00\x00\x00",
                cache_dir=cache)
            self.assertEqual(len(calls), 1)
            self.assertTrue(data.startswith(b"P6"))


if __name__ == "__main__":
    unittest.main()
