import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "builder" / "ps3native_builder.py"


class BuilderTests(unittest.TestCase):
    def test_plan_prepares_ipa_and_data_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "game"
            executable = game_dir / "PS3_GAME" / "USRDIR" / "EBOOT.BIN"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"synthetic-eboot")
            (game_dir / "PS3_GAME" / "PARAM.SFO").write_bytes(b"TEST00000")
            digest = hashlib.sha256(b"synthetic-eboot").hexdigest()

            profile = {
                "schemaVersion": 1,
                "titleId": "TEST00000",
                "region": "TEST",
                "appVersion": "1.00",
                "format": "disc",
                "executables": [
                    {"path": "PS3_GAME/USRDIR/EBOOT.BIN", "sha256": digest}
                ],
                "engine": {"abi": 1, "ps3recompCommit": "e85647a"},
                "status": "research",
            }
            profile_path = tmp_path / "profile.json"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            out = tmp_path / "output"

            result = subprocess.run(
                [
                    sys.executable,
                    str(BUILDER),
                    "plan",
                    "--profile",
                    str(profile_path),
                    "--game-dir",
                    str(game_dir),
                    "--out",
                    str(out),
                ],
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            title_out = out / "TEST00000"
            self.assertTrue((title_out / "data" / "dev_hdd0").is_dir())
            self.assertTrue((title_out / "data" / "savedata").is_dir())
            manifest = json.loads((title_out / "plan-manifest.json").read_text())
            self.assertTrue(manifest["readyToCompile"])
            self.assertIsNone(manifest["ipa"])  # plan builds no IPA
            self.assertEqual(manifest["plannedOutputs"]["ipa"],
                             "TEST00000-PS3Native.ipa")
            self.assertFalse((title_out / "build-manifest.json").exists())
            self.assertIn("no IPA built yet",
                          (title_out / "PLAN.txt").read_text())


if __name__ == "__main__":
    unittest.main()


def _record(name: bytes, extent: int, size: int, is_dir: bool) -> bytes:
    length = 33 + len(name) + (0 if len(name) % 2 else 1)
    record = bytearray(length)
    record[0] = length
    record[2:6] = extent.to_bytes(4, "little")
    record[6:10] = extent.to_bytes(4, "big")
    record[10:14] = size.to_bytes(4, "little")
    record[14:18] = size.to_bytes(4, "big")
    record[25] = 2 if is_dir else 0
    record[32] = len(name)
    record[33:33 + len(name)] = name
    return bytes(record)


class IsoInspectionTests(unittest.TestCase):
    def test_inspect_iso_finds_bles00758_and_eboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / "bakugan.iso"
            image = bytearray(30 * 2048)
            pvd = bytearray(2048)
            pvd[0] = 1
            pvd[1:6] = b"CD001"
            pvd[156:190] = _record(b"\x00", 20, 2048, True).ljust(34, b"\x00")
            image[16 * 2048:17 * 2048] = pvd
            image[20 * 2048:20 * 2048 + 40] = _record(b"PS3_GAME", 21, 2048, True)
            records = b"".join([
                _record(b"PARAM.SFO;1", 24, 9, False),
                _record(b"USRDIR", 22, 2048, True),
            ])
            image[21 * 2048:21 * 2048 + len(records)] = records
            image[22 * 2048:22 * 2048 + 44] = _record(b"EBOOT.BIN;1", 25, 6, False)
            image[24 * 2048:24 * 2048 + 9] = b"BLES00758"
            image[25 * 2048:25 * 2048 + 6] = b"EBOOT!"
            iso.write_bytes(image)

            result = subprocess.run(
                [sys.executable, str(BUILDER), "inspect-iso", "--iso", str(iso)],
                check=False, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["detectedTitleId"], "BLES00758")
            self.assertTrue(data["readyForProfileHashing"])
            self.assertEqual(
                data["files"]["PS3_GAME/USRDIR/EBOOT.BIN"]["sha256"],
                hashlib.sha256(b"EBOOT!").hexdigest(),
            )


class IsoExtractionTests(unittest.TestCase):
    def test_extract_iso_writes_files_and_inventories_executables(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            iso = tmp_path / "game.iso"
            image = bytearray(30 * 2048)
            pvd = bytearray(2048)
            pvd[0] = 1
            pvd[1:6] = b"CD001"
            pvd[156:190] = _record(b"\x00", 20, 2048, True).ljust(34, b"\x00")
            image[16 * 2048:17 * 2048] = pvd
            image[20 * 2048:20 * 2048 + 40] = _record(b"PS3_GAME", 21, 2048, True)
            records = b"".join([
                _record(b"PARAM.SFO;1", 24, 9, False),
                _record(b"USRDIR", 22, 2048, True),
            ])
            image[21 * 2048:21 * 2048 + len(records)] = records
            image[22 * 2048:22 * 2048 + 44] = _record(b"EBOOT.BIN;1", 25, 6, False)
            image[24 * 2048:24 * 2048 + 9] = b"BLES00758"
            image[25 * 2048:25 * 2048 + 6] = b"EBOOT!"
            iso.write_bytes(image)
            out = tmp_path / "extracted"
            result = subprocess.run(
                [sys.executable, str(BUILDER), "extract-iso", "--iso", str(iso), "--out", str(out)],
                check=False, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((out / "PS3_GAME/USRDIR/EBOOT.BIN").read_bytes(), b"EBOOT!")
            data = json.loads(result.stdout)
            self.assertEqual(data["fileCount"], 2)
            self.assertEqual(data["executables"][0]["path"], "PS3_GAME/USRDIR/EBOOT.BIN")


class LiftTests(unittest.TestCase):
    def test_lift_orchestrates_ps3recomp_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tools = tmp_path / "ps3recomp" / "tools"
            tools.mkdir(parents=True)
            scripts = {
                "ppu_loader.py": "import pathlib,sys; out=pathlib.Path(sys.argv[sys.argv.index('-o')+1]); (out/'EBOOT.functions.json').write_text('[]'); (out/'EBOOT.imports.json').write_text('[]')",
                "ppu_lifter.py": "import pathlib,sys; out=pathlib.Path(sys.argv[sys.argv.index('--output')+1]); (out/'ppu_recomp_000.cpp').write_text('// lifted')",
                "gen_hle_nids.py": "import pathlib,sys; pathlib.Path(sys.argv[sys.argv.index('--out')+1]).write_text('// nids')",
                "extract_spu_images.py": "import pathlib,sys; out=pathlib.Path(sys.argv[sys.argv.index('-o')+1]); (out/'spu_0000.elf').write_bytes(b'\\x7fELF')",
                "build_spu_workloads.py": "import pathlib,sys; pathlib.Path(sys.argv[sys.argv.index('--out')+1]).write_text('// spu')",
                "extract_jobmods.py": "# fake",
                "lift_jobmods.py": "# fake",
                "spu_lifter.py": "# fake",
                "wrap_spu_elf.py": "# fake",
            }
            for name, body in scripts.items():
                (tools / name).write_text(body)
            elf = tmp_path / "EBOOT.elf"
            elf.write_bytes(b"\x7fELFsynthetic")
            out = tmp_path / "build"
            result = subprocess.run(
                [sys.executable, str(BUILDER), "lift", "--ps3recomp", str(tmp_path / "ps3recomp"),
                 "--elf", str(elf), "--title-id", "TEST00000", "--out", str(out)],
                check=False, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            manifest = json.loads((out / "lift-manifest.json").read_text())
            self.assertEqual(manifest["ppuChunks"], ["ppu_recomp_000.cpp"])
            self.assertEqual(manifest["spuImages"], ["spu_0000.elf"])
            self.assertTrue(manifest["privateGuestCode"])


class MultiExtentIsoTests(unittest.TestCase):
    def test_multi_extent_file_concatenates_in_record_order(self):
        # Bakugan D00.ARC: two ISO9660 extents, first flagged 0x80.
        # Old extractor kept only the last extent (817 MB of 1.89 GB).
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            iso = tmp_path / "game.iso"
            image = bytearray(40 * 2048)
            pvd = bytearray(2048)
            pvd[0] = 1
            pvd[1:6] = b"CD001"
            pvd[156:190] = _record(b"\x00", 20, 2048, True).ljust(34, b"\x00")
            image[16 * 2048:17 * 2048] = pvd
            image[20 * 2048:20 * 2048 + 40] = _record(b"PS3_GAME", 21, 2048, True)
            image[21 * 2048:21 * 2048 + 44] = _record(b"USRDIR", 22, 2048, True)
            first = bytearray(_record(b"D00.ARC;1", 24, 5, False))
            first[25] = 0x80  # multi-extent: more extents follow
            records = bytes(first) + _record(b"D00.ARC;1", 25, 4, False)
            image[22 * 2048:22 * 2048 + len(records)] = records
            image[24 * 2048:24 * 2048 + 5] = b"FIRST"
            image[25 * 2048:25 * 2048 + 4] = b"LAST"
            iso.write_bytes(image)
            out = tmp_path / "extracted"
            result = subprocess.run(
                [sys.executable, str(BUILDER), "extract-iso",
                 "--iso", str(iso), "--out", str(out)],
                check=False, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            arc = out / "PS3_GAME" / "USRDIR" / "D00.ARC"
            self.assertEqual(arc.read_bytes(), b"FIRSTLAST")
