"""Regression tests for the second Python audit pass."""
import hashlib
import json
import os
import plistlib
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "builder"))
sys.path.insert(0, str(ROOT / "tools"))
import guest_build  # noqa: E402
import pipeline  # noqa: E402
import png_icon  # noqa: E402
import ps3native_app as app  # noqa: E402
import ps3native_builder as builder  # noqa: E402
import spu_overlays  # noqa: E402
from validate_profile import validate  # noqa: E402
from test_builder import _record  # noqa: E402
from test_pipeline import make_fake_ps3recomp, make_iso, make_profile  # noqa: E402
from test_spu_overlays import fake_tools, make_elf_with_module, make_paa  # noqa: E402


def _profile(tmp, **over):
    data = {
        "schemaVersion": 1, "titleId": "BLES00758", "region": "EU",
        "appVersion": "1.00", "format": "disc",
        "executables": [{"path": "PS3_GAME/USRDIR/EBOOT.BIN",
                         "sha256": "a" * 64}],
        "engine": {"abi": 1, "ps3recompCommit": "e85647a"},
        "status": "research"}
    data.update(over)
    path = Path(tmp) / "p.json"
    path.write_text(json.dumps(data))
    return path


class ValidateTests(unittest.TestCase):
    def test_dollar_newline_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            for over in ({"titleId": "BLES00758\n"},
                         {"executables": [{"path": "a/b", "sha256": "a" * 64 + "\n"}]},
                         {"engine": {"abi": 1, "ps3recompCommit": "e85647a\n"}}):
                self.assertTrue(validate(_profile(tmp, **over)), over)

    def test_unsafe_paths_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("C:/evil", "a:b", "a|b", "a?b", "a/b.", "a/CON.txt",
                        "a/b\nc", "/abs", "a//b"):
                over = {"executables": [{"path": bad, "sha256": "a" * 64}]}
                self.assertTrue(validate(_profile(tmp, **over)), bad)

    def test_load_profile_value_error_not_systemexit(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                builder.load_profile(_profile(tmp, titleId="bad"))


class PngTests(unittest.TestCase):
    def _png(self, chunks):
        def chunk(kind, payload):
            return (struct.pack(">I", len(payload)) + kind + payload
                    + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))
        return b"\x89PNG\r\n\x1a\n" + b"".join(chunk(k, v) for k, v in chunks)

    def test_trailing_after_iend_rejected(self):
        good = png_icon.encode_png_rgb(1, 1, b"\x01\x02\x03")
        with self.assertRaises(ValueError):
            png_icon.decode_png(good + b"junk")

    def test_gray_trns_transparent_pixel(self):
        ihdr = struct.pack(">IIBBBBB", 2, 1, 8, 0, 0, 0, 0)
        data = self._png([(b"IHDR", ihdr),
                          (b"tRNS", struct.pack(">H", 7)),
                          (b"IDAT", zlib.compress(b"\x00\x07\x09")),
                          (b"IEND", b"")])
        _w, _h, rgb = png_icon.decode_png(data)
        self.assertEqual(rgb, b"\x00\x00\x00\x09\x09\x09")

    def test_trns_validation(self):
        ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
        data = self._png([(b"IHDR", ihdr), (b"tRNS", b"\x00"),
                          (b"IDAT", zlib.compress(b"\x00\x01\x02\x03\x04")),
                          (b"IEND", b"")])
        with self.assertRaises(ValueError):
            png_icon.decode_png(data)

    def test_icon_set_decodes_once(self):
        src = png_icon.encode_png_rgb(4, 4, bytes(48))
        orig = png_icon.decode_png
        calls = []
        png_icon.decode_png = lambda d: (calls.append(1), orig(d))[1]
        try:
            icons = png_icon.icon_set(src)
        finally:
            png_icon.decode_png = orig
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(icons), len(png_icon.ICON_SIZES))


class OverlayTests(unittest.TestCase):
    def test_engine_and_paa_both_lifted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            usrdir = base / "USRDIR"; usrdir.mkdir()
            make_paa(usrdir, True)
            elf = base / "EBOOT.elf"
            elf.write_bytes(make_elf_with_module())
            info = spu_overlays.lift_overlays(
                fake_tools(base / "tools"), elf, usrdir, base / "lift",
                "BLES00758", log=lambda m: None)
            self.assertEqual(info["source"], "engine-elf+paa-archive")
            self.assertEqual(info["modules"], 2)
            reg = (base / "lift/spu/spu_audio_overlays.c").read_text()
            self.assertIn("ps3native_bles00758_engine_jobmods", reg)
            self.assertIn("ps3native_bles00758_paa_jobmods", reg)

    def test_invalid_registry_preserves_previous(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            usrdir = base / "USRDIR"; usrdir.mkdir()
            (usrdir / "x.sdat").write_bytes(b"NPD")
            tools = fake_tools(base / "tools")
            # lifter exits 0 but writes garbage registry, no sources
            (tools / "tools/lift_jobmods.py").write_text(
                "import pathlib,sys\n"
                "a=sys.argv; reg=pathlib.Path(a[a.index('--register')+1])\n"
                "reg.parent.mkdir(parents=True,exist_ok=True)\n"
                "reg.write_text('garbage')\n")
            lift = base / "lift"
            reg = lift / "spu" / spu_overlays.REGISTRY_NAME
            reg.parent.mkdir(parents=True)
            reg.write_text("/* previous good */\n")
            info = spu_overlays.lift_overlays(
                tools, base / "missing.elf", usrdir, lift,
                "BLES00758", log=lambda m: None)
            self.assertEqual(info["source"], "preserved-existing")
            self.assertIn("previous good", reg.read_text())

    def test_paa_index_cap_and_magic_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            usrdir = Path(tmp)
            big = usrdir / "EBOOT.BIN"
            with big.open("wb") as fh:
                fh.truncate(spu_overlays.MAX_PAA_INDEX_BYTES + 1)
            (usrdir / "EBOOT.ARC").write_bytes(b"x")
            self.assertEqual(spu_overlays.paa_archives(usrdir), [])


class PipelineUnitTests(unittest.TestCase):
    def test_explicit_paths_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope"
            for fn in (pipeline.find_ps3recomp,
                       pipeline.find_self_decryptor,
                       pipeline.find_shell_ipa):
                with self.assertRaises(pipeline.PipelineBlocked):
                    fn(missing)

    def test_copy_tree_same_size_prune_symlink_empty_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src, dst = base / "src", base / "dst"
            (src / "empty").mkdir(parents=True)
            (src / "a.bin").write_bytes(b"AAAA")
            dst.mkdir()
            (dst / "a.bin").write_bytes(b"BBBB")  # same size, stale
            os.utime(dst / "a.bin", ns=(0, 0))
            (dst / "stale.bin").write_bytes(b"old")
            outside = base / "outside.txt"
            outside.write_bytes(b"secret")
            try:
                (src / "link.txt").symlink_to(outside)
                (dst / "b.bin").symlink_to(outside)
            except OSError:
                pass
            (src / "b.bin").write_bytes(b"data")
            pipeline._copy_tree_resumable(src, dst, lambda m: None)
            self.assertEqual((dst / "a.bin").read_bytes(), b"AAAA")
            self.assertFalse((dst / "stale.bin").exists())
            self.assertTrue((dst / "empty").is_dir())
            self.assertEqual((dst / "b.bin").read_bytes(), b"data")
            self.assertEqual(outside.read_bytes(), b"secret")
            self.assertFalse((dst / "link.txt").exists())

    def test_halt_scan_comments_and_calls_not_definitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp)
            (rec / "ppu_recomp.h").write_text(
                "void func_00000001(ppu_context*);\n"
                "void func_00000002(ppu_context*);\n"
                "/* void func_00000003(ppu_context*); */\n")
            (rec / "ppu_recomp_000.cpp").write_text(
                "void caller(ppu_context* c){ func_00000001(c); }\n"
                "// void func_00000002(ppu_context*) {}\n"
                "const char* s = \"void func_00000001(ppu_context*) {}\";\n")
            text = pipeline.halt_stubs_text(rec)
            self.assertIn("void func_00000001(ppu_context*) {", text)
            self.assertIn("void func_00000002(ppu_context*) {", text)
            self.assertNotIn("func_00000003", text)

    def test_mailbox_patch_checks(self):
        good = (
            '#include "ps3emu/log_first.h"\n'
            "void f(){ spu_channel c;\n"
            "        if (spu_channel_has_data(&c->ch_in_mbox)) {\n"
            "        spu_channel_write(&c->ch_in_mbox, val);\n"
            "        spu_ch_wake(c); }\n"
            "if (code == 128) spu_channel_write(&spu->ch_in_mbox, result);\n"
            "if (code < 64) spu_channel_write(&spu->ch_in_mbox, result);\n")
        out = pipeline.patched_lv2_register_text(good, Path("/x"))
        self.assertIn("ps3native_spu_channel_try_write", out)
        self.assertIn("push_front(&spu->ch_in_mbox, result)", out)
        missing_ack = good.replace(
            "if (code < 64) spu_channel_write(&spu->ch_in_mbox, result);\n", "")
        with self.assertRaises(pipeline.PipelineBlocked):
            pipeline.patched_lv2_register_text(missing_ack, Path("/x"))

    def test_package_rejects_missing_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            guest = base / "guest.dylib"; guest.write_bytes(b"g" * 32)
            shell = base / "shell.ipa"
            with zipfile.ZipFile(shell, "w") as z:
                info = zipfile.ZipInfo("Payload/A.app/A")
                info.external_attr = 0o755 << 16
                info.create_system = 3
                z.writestr(info, b"bin")
                z.writestr("Payload/A.app/Info.plist", plistlib.dumps(
                    {"CFBundleExecutable": "Missing"}))
            with self.assertRaises(ValueError):
                pipeline._package_ipa(shell, guest, base / "out",
                                      "BLES00758", lambda m: None)

    def test_entry_present_dims_from_settings(self):
        shim = pipeline.entry_shim()
        self.assertIn('getenv("RSX_W")', shim)
        self.assertNotIn("ps3native_present_init(1280, 720)", shim)

    def test_sfo_bounds_and_duplicate_first_wins(self):
        # key table at 36, data table after keys
        keys = b"TITLE\x00TITLE\x00"
        data = b"First\x00Second\x00"
        key_table = 20 + 32
        data_table = key_table + len(keys)
        blob = bytearray(data_table + len(data))
        blob[:4] = b"\x00PSF"
        struct.pack_into("<III", blob, 8, key_table, data_table, 2)
        struct.pack_into("<HHIII", blob, 20, 0, 0x0204, 6, 6, 0)
        struct.pack_into("<HHIII", blob, 36, 6, 0x0204, 7, 7, 6)
        blob[key_table:key_table + len(keys)] = keys
        blob[data_table:] = data
        self.assertEqual(pipeline.parse_param_sfo(bytes(blob))["TITLE"],
                         "First")


class BuilderTests2(unittest.TestCase):
    def test_iso_empty_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / "x.iso"
            image = bytearray(30 * 2048)
            pvd = bytearray(2048)
            pvd[0] = 1; pvd[1:6] = b"CD001"
            pvd[156:190] = _record(b"\x00", 20, 2048, True).ljust(34, b"\x00")
            image[16 * 2048:17 * 2048] = pvd
            image[20 * 2048:20 * 2048 + 40] = _record(b"EMPTY", 0, 0, True)
            iso.write_bytes(image)
            self.assertEqual(builder.iso_directories(iso), ["EMPTY"])
            out = Path(tmp) / "out"
            report = builder.extract_iso(iso, out)
            self.assertTrue((out / "EMPTY").is_dir())
            self.assertEqual(report["directoryCount"], 1)

    def test_commit_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".ps3native-commit").write_text("a" * 40)
            self.assertEqual(builder.ps3recomp_commit(root), "a" * 40)
            with self.assertRaises(RuntimeError):
                builder.verify_ps3recomp_commit(root, "b" * 40)
            builder.verify_ps3recomp_commit(root, "a" * 7)

    def test_plan_does_not_clobber_build_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            game = base / "game"
            exe = game / "PS3_GAME/USRDIR/EBOOT.BIN"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"eboot")
            (game / "PS3_GAME/PARAM.SFO").write_bytes(b"BLES00758")
            profile = _profile(base, executables=[{
                "path": "PS3_GAME/USRDIR/EBOOT.BIN",
                "sha256": hashlib.sha256(b"eboot").hexdigest()}])
            out = base / "out" / "BLES00758"
            out.mkdir(parents=True)
            (out / "build-manifest.json").write_text('{"ipa": "real.ipa"}')
            rc = builder.main(["plan", "--profile", str(profile),
                               "--game-dir", str(game),
                               "--out", str(base / "out")])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(
                (out / "build-manifest.json").read_text())["ipa"],
                "real.ipa")
            self.assertTrue((out / "plan-manifest.json").is_file())


class CompileFingerprintTests(unittest.TestCase):
    def test_header_define_stub_toolchain_in_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "a.c"; src.write_text("int a;")
            inc = base / "inc"; inc.mkdir()
            hdr = inc / "h.h"; hdr.write_text("#define X 1")
            fp1 = guest_build.compile_fingerprint([src], [inc], {})
            hdr.write_text("#define X 2")  # same size header edit
            fp2 = guest_build.compile_fingerprint([src], [inc], {})
            self.assertNotEqual(fp1, fp2)
            fp3 = guest_build.compile_fingerprint(
                [src], [inc], {src: ["-DFOO=1"]})
            self.assertNotEqual(fp2, fp3)
            src.write_text("int b;")  # same size source edit
            fp4 = guest_build.compile_fingerprint(
                [src], [inc], {src: ["-DFOO=1"]})
            self.assertNotEqual(fp3, fp4)


class GuiTests(unittest.TestCase):
    def test_tracker_overlay_stage_and_mismatch(self):
        t = app.StageTracker()
        t.feed("[lift] lifting…")
        t.feed("[lift:spu-overlays] already done, skipping")
        self.assertEqual(t.states["lift"], "done")
        t2 = app.StageTracker()
        t2.feed("[verify] hash mismatch")
        self.assertNotEqual(t2.states["verify"], "done")

    def test_profile_for_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            profs = Path(tmp)
            (profs / "a.json").write_text(json.dumps({
                "schemaVersion": 1, "titleId": "ABCD12345",
                "region": "EU", "appVersion": "1", "format": "disc",
                "executables": [{"path": "x", "sha256": "a" * 64}],
                "engine": {"abi": 1, "ps3recompCommit": "e85647a"},
                "status": "research"}))
            self.assertEqual(
                app.profile_for_title("ABCD12345", profs).name, "a.json")
            self.assertIsNone(app.profile_for_title("ZZZZ99999", profs))

    def test_cli_profile_arg_errors(self):
        self.assertEqual(app.run_cli(
            ["build", "x.iso", "--profile", "/nope.json"]), 2)
        self.assertEqual(app.run_cli(["build"]), 2)


@unittest.skipUnless(guest_build.doctor()["ready"], "LLVM not installed")
class StaleRevisionTests(unittest.TestCase):
    def test_same_size_stale_extract_and_data_repaired(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            iso, profile = base / "g.iso", base / "p.json"
            make_iso(iso); make_profile(profile)
            fake = make_fake_ps3recomp(base / "ps3recomp")
            work, out = base / "work", base / "out"
            pipeline.build_game(iso, profile, work, out,
                                log=lambda m: None, ps3recomp=fake)
            extracted_bin = (work / "BLES00758/extracted/PS3_GAME"
                             "/USRDIR/EBOOT.BIN")
            data_bin = out / "BLES00758/data/PS3_GAME/USRDIR/EBOOT.BIN"
            for path in (extracted_bin, data_bin):
                raw = bytearray(path.read_bytes())
                raw[0] ^= 0xFF  # same-size corruption
                path.write_bytes(bytes(raw))
            pipeline.build_game(iso, profile, work, out,
                                log=lambda m: None, ps3recomp=fake)
            self.assertEqual(extracted_bin.read_bytes(),
                             data_bin.read_bytes())
            self.assertNotEqual(extracted_bin.read_bytes()[0],
                                data_bin.read_bytes()[0] ^ 0xFF)


if __name__ == "__main__":
    unittest.main()


class MoreAuditTests(unittest.TestCase):
    def test_overlay_spu_define(self):
        overlay = Path("/lift/spu-overlays/engine/jobmod_x/spu_recomp.c")
        reg = Path("/lift/spu-overlays/engine/register.c")
        flags = pipeline._source_flags([overlay, reg], [])
        self.assertEqual(flags[overlay], ["-DSPU_USE_DISPATCH_MT"])
        self.assertEqual(flags[reg], ["-DSPU_USE_DISPATCH_MT"])

    def test_stale_ipa_case_and_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "old.IPA").write_bytes(b"x")
            (out / "keep.txt").write_bytes(b"x")
            (out / "dir.ipa").mkdir()
            pipeline._remove_stale_ipas(out, lambda m: None)
            self.assertFalse((out / "old.IPA").exists())
            self.assertTrue((out / "keep.txt").exists())
            self.assertTrue((out / "dir.ipa").is_dir())

    def test_runtime_include_dirs_missing_raises(self):
        import runtime_link
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                runtime_link.runtime_include_dirs(Path(tmp))

    def test_gui_disabled_unbinds_and_bounded_queues(self):
        src = (ROOT / "app/ps3native_app.py").read_text()
        self.assertIn("canvas.tag_unbind(tag, seq)", src)
        self.assertIn("queue.Queue(maxsize=", src)
        self.assertIn("except SystemExit", src)

    def test_cached_ppm_oversize_rerenders(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            app.cached_ppm("big", lambda: b"P6\n1 1\n255\nabc",
                           cache_dir=cache)
            f = next(cache.glob("*.ppm"))
            with f.open("wb") as fh:
                fh.truncate(app._CACHE_MAX_BYTES + 1)
            calls = []
            app.cached_ppm("big", lambda: (calls.append(1),
                                           b"P6\n1 1\n255\nabc")[1],
                           cache_dir=cache)
            self.assertEqual(calls, [1])

    def test_compile_fail_fast_kills_slow_chunk(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bindir = base / "bin"; bindir.mkdir()
            clang = bindir / "clang"
            clang.write_text(
                "#!/usr/bin/env python3\n"
                "import sys,time\n"
                "sys.exit(print('fake 1')) if '--version' in sys.argv else None\n"
                "src=' '.join(sys.argv)\n"
                "sys.exit(3) if 'bad' in src else time.sleep(30)\n")
            lld = bindir / "ld64.lld"
            lld.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "sys.exit(print('fake 1')) if '--version' in sys.argv else None\n")
            clang.chmod(0o755); lld.chmod(0o755)
            srcs = []
            for name in ("bad.c", "slow.c"):
                p = base / name; p.write_text("int x;"); srcs.append(p)
            orig = guest_build.doctor
            guest_build.doctor = lambda: {"ready": True, "hint": None,
                "clang": str(clang), "lld": str(lld)}
            guest_build._TOOLCHAIN_CACHE.clear()
            try:
                t0 = time.monotonic()
                with self.assertRaises(RuntimeError):
                    guest_build.compile_guest(
                        srcs, base / "guest.dylib", jobs=2,
                        log=lambda m: None)
                self.assertLess(time.monotonic() - t0, 10)
            finally:
                guest_build.doctor = orig
                guest_build._TOOLCHAIN_CACHE.clear()
