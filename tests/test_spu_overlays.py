import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import spu_overlays  # noqa: E402


def make_elf_with_module() -> bytes:
    blob = bytearray(0x2000)
    blob[:4] = b"\x7fELF"
    blob[4] = 2
    blob[5] = 2
    struct.pack_into(">Q", blob, 0x20, 0x40)      # phoff
    struct.pack_into(">HH", blob, 0x36, 0x38, 1)  # phentsize, phnum
    # PT_LOAD off=0x1000 vaddr=0x10000 filesz=0x1000
    struct.pack_into(">IIQQQQ", blob, 0x40, 1, 5, 0x1000, 0x10000, 0x10000, 0x1000)
    mod = 0x1000 + 0x100
    struct.pack_into(">II", blob, mod + 0x10, 0x40, 0x200)  # entry, image
    blob[mod + 0x20:mod + 0x24] = b"\xc0\xde\xc0\xde"
    struct.pack_into(">I", blob, mod + 0x28, 0x4000)
    return bytes(blob)


def fake_tools(root: Path) -> Path:
    tools = root / "tools"
    tools.mkdir(parents=True)
    for name in spu_overlays.OVERLAY_TOOLS:
        (tools / name).write_text("# fake\n")
    (tools / "lift_jobmods.py").write_text(
        "import pathlib,sys\n"
        "a=sys.argv\n"
        "out=pathlib.Path(a[a.index('--out')+1]); reg=pathlib.Path(a[a.index('--register')+1])\n"
        "prefix=a[a.index('--symbol-prefix')+1]\n"
        "d=out/'jobmod_fake'; d.mkdir(parents=True,exist_ok=True)\n"
        "(d/'spu_recomp.c').write_text('int fake_overlay;')\n"
        "reg.parent.mkdir(parents=True,exist_ok=True)\n"
        "reg.write_text(f'void {prefix}_jobmods_register_all(void){{}}')\n")
    (tools / "extract_jobmods.py").write_text(
        "import pathlib,struct,sys\n"
        "out=pathlib.Path(sys.argv[sys.argv.index('--out')+1]); out.mkdir(parents=True,exist_ok=True)\n"
        "raw=bytearray(0x200); struct.pack_into('>II',raw,0x10,0x40,0x220); raw[0x20:0x24]=b'\\xc0\\xde\\xc0\\xde'; struct.pack_into('>I',raw,0x28,0x4000)\n"
        "(out/'jobmod_fake.bin').write_bytes(bytes(raw))\n")
    return root


class OverlayTests(unittest.TestCase):
    def test_find_engine_modules(self):
        mods = spu_overlays.find_engine_modules(make_elf_with_module())
        self.assertEqual(mods, [(0x10100, 0x200 - 32)])
        self.assertEqual(spu_overlays.find_engine_modules(b"nope"), [])

    def test_engine_lift_and_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            elf = base / "EBOOT.elf"
            elf.write_bytes(make_elf_with_module())
            usrdir = base / "USRDIR"; usrdir.mkdir()
            info = spu_overlays.lift_overlays(
                fake_tools(base / "ps3recomp"), elf, usrdir,
                base / "lift", "BLES00758", log=lambda m: None)
            self.assertEqual(info["source"], "engine-elf")
            self.assertEqual(info["modules"], 1)
            srcs = spu_overlays.overlay_sources(base / "lift")
            self.assertEqual([s.name for s in srcs],
                             ["spu_recomp.c", "register.c",
                              "spu_audio_overlays.c"])
            self.assertIn("ps3native_bles00758_jobmods_register_all",
                          srcs[-1].read_text())

    def test_sdata_lift(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            elf = base / "EBOOT.elf"
            elf.write_bytes(b"\x7fELF" + b"\0" * 64)
            usrdir = base / "USRDIR"; usrdir.mkdir()
            (usrdir / "data.sdat").write_bytes(b"NPD")
            info = spu_overlays.lift_overlays(
                fake_tools(base / "ps3recomp"), elf, usrdir,
                base / "lift", "BLES00758", log=lambda m: None)
            self.assertEqual(info["source"], "sdata")
            self.assertEqual(info["modules"], 1)

    def test_empty_registry_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            elf = base / "EBOOT.elf"
            elf.write_bytes(b"\x7fELF" + b"\0" * 64)
            usrdir = base / "USRDIR"; usrdir.mkdir()
            info = spu_overlays.lift_overlays(
                None, elf, usrdir, base / "lift", "BLES00758",
                log=lambda m: None)
            self.assertEqual(info["source"], "none")
            reg = base / "lift/spu/spu_audio_overlays.c"
            self.assertIn("jobmods_register_all", reg.read_text())
            fp1 = spu_overlays.overlay_fingerprint(elf, usrdir, None)
            (usrdir / "data.sdat").write_bytes(b"NPD")
            self.assertNotEqual(
                fp1, spu_overlays.overlay_fingerprint(elf, usrdir, None))


if __name__ == "__main__":
    unittest.main()


def make_paa(usrdir: Path, with_module: bool) -> None:
    mod = bytearray(0x200)
    struct.pack_into(">II", mod, 0x10, 0x40, 0x200)
    mod[0x20:0x24] = b"\xc0\xde\xc0\xde"
    struct.pack_into(">I", mod, 0x28, 0x4000)
    entry = bytes(mod) if with_module else b"plain-data" * 8
    name = b"sound/plugin.bin\x00"
    header = 0x20
    offsets_at = header + 16
    name_off = offsets_at + 4
    idx = bytearray(name_off + len(name))
    idx[:4] = b"PAA\x00"
    struct.pack_into(">IIII", idx, 4, 0x10000, 1, header, offsets_at)
    struct.pack_into(">II", idx, header, name_off, len(entry))
    struct.pack_into(">I", idx, offsets_at, 0x10)
    idx[name_off:name_off + len(name)] = name
    (usrdir / "D00.BIN").write_bytes(bytes(idx))
    (usrdir / "D00.ARC").write_bytes(b"\x00" * 0x10 + entry)


class PaaArchiveTests(unittest.TestCase):
    def test_parse_and_scan_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            usrdir = Path(tmp); make_paa(usrdir, True)
            entries = spu_overlays.parse_paa_index(
                (usrdir / "D00.BIN").read_bytes())
            self.assertEqual(entries, [("sound/plugin.bin", 0x200, 0x10)])
            mods = spu_overlays.archive_modules(usrdir)
            self.assertEqual(len(mods), 1)
            self.assertEqual(len(mods[0]), 0x200 - 32)

    def test_no_module_archive_is_empty_not_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            usrdir = Path(tmp); make_paa(usrdir, False)
            self.assertEqual(spu_overlays.archive_modules(usrdir), [])
            self.assertEqual(spu_overlays.parse_paa_index(b"junk"), [])

    def test_archive_lift_registers(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            usrdir = base / "USRDIR"; usrdir.mkdir()
            make_paa(usrdir, True)
            elf = base / "EBOOT.elf"; elf.write_bytes(b"not elf")
            info = spu_overlays.lift_overlays(
                fake_tools(base / "tools-root"), elf, usrdir,
                base / "lift", "BLES00758", log=lambda *a: None)
            self.assertEqual(info["source"], "paa-archive")
            self.assertEqual(info["modules"], 1)
            self.assertTrue((base / "lift/spu/spu_audio_overlays.c").is_file())
