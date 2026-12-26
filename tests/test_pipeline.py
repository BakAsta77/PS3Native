import hashlib
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "builder"))
import guest_build  # noqa: E402
import pipeline  # noqa: E402
from test_builder import _record  # noqa: E402

EBOOT_BIN = b"SCE-synthetic-eboot"
EBOOT_ELF = b"\x7fELFsynthetic"


def make_iso(path: Path) -> None:
    """Synthetic ISO9660: PS3_GAME/{PARAM.SFO, USRDIR/{EBOOT.BIN,EBOOT.elf}}"""
    image = bytearray(40 * 2048)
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
    records = b"".join([
        _record(b"EBOOT.BIN;1", 25, len(EBOOT_BIN), False),
        _record(b"EBOOT.ELF;1", 26, len(EBOOT_ELF), False),
    ])
    image[22 * 2048:22 * 2048 + len(records)] = records
    image[24 * 2048:24 * 2048 + 9] = b"BLES00758"
    image[25 * 2048:25 * 2048 + len(EBOOT_BIN)] = EBOOT_BIN
    image[26 * 2048:26 * 2048 + len(EBOOT_ELF)] = EBOOT_ELF
    path.write_bytes(image)


def make_profile(path: Path, eboot: bytes = EBOOT_BIN) -> None:
    path.write_text(json.dumps({
        "schemaVersion": 1, "titleId": "BLES00758", "region": "Europe",
        "appVersion": "01.00", "format": "disc",
        "executables": [{"path": "PS3_GAME/USRDIR/EBOOT.BIN",
                         "sha256": hashlib.sha256(eboot).hexdigest()}],
        "engine": {"abi": 1, "ps3recompCommit": "e85647a"},
        "status": "research",
    }), encoding="utf-8")


def make_fake_ps3recomp(root: Path) -> Path:
    tools = root / "tools"
    tools.mkdir(parents=True)
    scripts = {
        "ppu_loader.py": "import pathlib,sys; out=pathlib.Path(sys.argv[sys.argv.index('-o')+1]); (out/'EBOOT.functions.json').write_text('[]'); (out/'EBOOT.imports.json').write_text('[]')",
        "ppu_lifter.py": "import pathlib,sys; out=pathlib.Path(sys.argv[sys.argv.index('--output')+1]); (out/'ppu_recomp_000.cpp').write_text('extern \"C\" int guest_entry(){return 7;}')",
        "gen_hle_nids.py": "import pathlib,sys; pathlib.Path(sys.argv[sys.argv.index('--out')+1]).write_text('extern \"C\" int hle_nids(){return 0;}')",
        "extract_spu_images.py": "import pathlib,sys; out=pathlib.Path(sys.argv[sys.argv.index('-o')+1]); (out/'spu_0000.elf').write_bytes(b'\\x7fELF')",
        "build_spu_workloads.py": "import pathlib,sys; pathlib.Path(sys.argv[sys.argv.index('--out')+1]).write_text('int spu_workloads(){return 0;}')",
    }
    for name, body in scripts.items():
        (tools / name).write_text(body)
    return root


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.iso = self.base / "bakugan.iso"
        make_iso(self.iso)
        self.profile = self.base / "profile.json"
        make_profile(self.profile)
        self.work = self.base / "work"
        self.out = self.base / "output"
        self.logs: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, **kw):
        return pipeline.build_game(self.iso, self.profile, self.work,
                                   self.out, log=self.logs.append, **kw)

    @unittest.skipUnless(guest_build.doctor()["ready"], "LLVM not installed")
    def test_full_pipeline_packages_guest_and_data(self):
        fake = make_fake_ps3recomp(self.base / "ps3recomp")
        manifest = self.build(ps3recomp=fake)
        title_out = self.out / "BLES00758"
        self.assertTrue((title_out / "guest.dylib").is_file())
        self.assertGreater(manifest["guestBytes"], 0)
        self.assertEqual(
            (title_out / "data/PS3_GAME/USRDIR/EBOOT.BIN").read_bytes(),
            EBOOT_BIN)
        self.assertTrue((title_out / "data/dev_hdd0").is_dir())
        self.assertIn("external", (title_out / "INSTALL.txt").read_text())
        saved = json.loads((title_out / "build-manifest.json").read_text())
        self.assertEqual(saved["titleId"], "BLES00758")
        # User dump untouched.
        self.assertTrue(self.iso.is_file())

    @unittest.skipUnless(guest_build.doctor()["ready"], "LLVM not installed")
    def test_resume_skips_completed_stages(self):
        fake = make_fake_ps3recomp(self.base / "ps3recomp")
        self.build(ps3recomp=fake)
        self.logs.clear()
        self.build(ps3recomp=fake)
        joined = "\n".join(self.logs)
        self.assertIn("[extract] already done", joined)
        self.assertIn("[lift] already done", joined)
        self.assertIn("[compile] guest.dylib up to date", joined)

    def test_missing_lift_tools_blocks_with_clear_message(self):
        # Point env-free search at nothing: explicit empty dir + no elf issue
        # (synthetic ISO carries EBOOT.elf, so decrypt stage passes).
        with unittest.mock.patch.object(pipeline, "find_ps3recomp",
                                        return_value=None):
            with self.assertRaises(pipeline.PipelineBlocked) as ctx:
                self.build()
        self.assertIn("ps3recomp", str(ctx.exception))
        self.assertIn("skipped", str(ctx.exception))  # resumable promise

    def test_hash_mismatch_blocks_before_lift(self):
        make_profile(self.profile, eboot=b"different-revision")
        with self.assertRaises(pipeline.PipelineBlocked) as ctx:
            self.build()
        self.assertIn("hash mismatch", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()


class GuestSourcesTests(unittest.TestCase):
    def test_spu_subfolder_sources_and_entry_shim(self):
        import pipeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "recompiled").mkdir()
            (root / "recompiled" / "ppu_recomp_000.cpp").write_text("int a;")
            (root / "recompiled" / "ppu_hle_nids.cpp").write_text("int b;")
            spu = root / "spu" / "spu_0000_at_0063C400"
            spu.mkdir(parents=True)
            (spu / "spu_recomp.c").write_text("int c;")
            (root / "spu" / "spu_workloads.c").write_text("int d;")
            srcs = pipeline._guest_sources(
                root / "recompiled", root / "spu", root)
            names = [s.name for s in srcs]
            self.assertEqual(names, ["ppu_recomp_000.cpp", "ppu_hle_nids.cpp",
                                     "spu_recomp.c", "spu_workloads.c",
                                     "ps3native_entry.c"])
            shim = srcs[-1].read_text(encoding="utf-8")
            self.assertIn("ps3native_guest_entry", shim)
            # second call does not rewrite shim (mtime stable for cache)
            mtime = srcs[-1].stat().st_mtime
            pipeline._guest_sources(root / "recompiled", root / "spu", root)
            self.assertEqual(srcs[-1].stat().st_mtime, mtime)
