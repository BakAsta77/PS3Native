import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import zipfile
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
        "extract_jobmods.py": "# fake",
        "lift_jobmods.py": "# fake",
        "spu_lifter.py": "# fake",
        "wrap_spu_elf.py": "# fake",
    }
    for name, body in scripts.items():
        (tools / name).write_text(body)
    # Runtime-link selection validates the full pinned tree shape:
    # HLE lib dirs, runtime dirs, explicit scaffold/at3/msl sources.
    for d in ("system", "filesystem", "input", "audio", "video",
              "network", "spurs", "sync", "codec", "font", "misc",
              "hardware"):
        (root / "libs" / d).mkdir(parents=True, exist_ok=True)
    for d in ("diag", "memory", "platform", "ppu", "prx", "spu",
              "syscalls"):
        (root / "runtime" / d).mkdir(parents=True, exist_ok=True)
    (root / "include").mkdir(exist_ok=True)
    for rel in ("libs/video/rsx_shader_msl.cpp",
                "third_party/at3_stub/at3_stub.c",
                "runtime/ppu/ppu_loader.cpp",
                "runtime/ppu/ppu_hle.cpp",
                "runtime/ppu/ppu_fs.cpp",
                "runtime/ppu/ppu_sysprx.cpp",
                "runtime/spu/spu_dispatch_mt.c"):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("int fake_runtime_%s;" % f.stem.replace("-", "_"))
    sys_fs = root / "runtime" / "syscalls" / "sys_fs.c"
    sys_fs.write_text(
        "#include <stddef.h>\n#include <sys/stat.h>\n"
        "void ps3_vfs_ps3game_fallback(char* path, size_t cap)\n"
        "{ (void)path; (void)cap; }\n")
    return root


class TbdStubTests(unittest.TestCase):
    def test_tbd_exports_indentation(self):
        # lld rejects a .tbd whose exports-item `symbols:` is not
        # aligned with `targets:` (malformed TAPI) -- that broke
        # every guest link. Pin the structure without needing LLVM;
        # the full-pipeline tests prove lld accepts the files.
        for name in ("libSystem.tbd", "libc++.tbd"):
            lines = (ROOT / "app" / "stubs" / name).read_text().splitlines()
            item = next(i for i, ln in enumerate(lines)
                        if ln.strip().startswith("- targets:"))
            targets_indent = lines[item].index("targets:")
            symbols = next(ln for ln in lines[item + 1:]
                           if ln.strip().startswith("symbols:"))
            self.assertEqual(symbols.index("symbols:"), targets_indent,
                             name)
            self.assertIn("install-name:", "\n".join(lines), name)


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
        kw.setdefault("shell_ipa", None)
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
        # Missing shell: guest+data still produced, no IPA, clear warning.
        self.assertIsNone(manifest["ipa"])
        self.assertFalse((title_out / "BLES00758.ipa").exists())
        self.assertIn("WARNING: prebuilt shell not found",
                      "\n".join(self.logs))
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
                                     "ps3native_entry.c",
                                     "ps3native_halt_stubs.cpp"])
            shim = srcs[-2].read_text(encoding="utf-8")
            self.assertIn("ps3native_guest_entry", shim)
            # no ppu_recomp.h -> halt file exists but stubs nothing
            self.assertIn("No missing lifted functions",
                          srcs[-1].read_text(encoding="utf-8"))
            # second call does not rewrite generated files (cache-stable)
            mtimes = [s.stat().st_mtime for s in srcs[-2:]]
            pipeline._guest_sources(root / "recompiled", root / "spu", root)
            self.assertEqual([s.stat().st_mtime for s in srcs[-2:]], mtimes)

    def test_halt_stubs_for_declared_but_undefined_funcs(self):
        # Device 2026-12-26: dlopen died on func_0055F05C, declared
        # /* external */ in ppu_recomp.h, defined in no chunk.
        import pipeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rec = root / "recompiled"
            rec.mkdir()
            (rec / "ppu_recomp.h").write_text(
                "struct ppu_context;\n"
                "void func_00010230(ppu_context* ctx);\n"
                "void func_0055F05C(ppu_context* ctx); /* external */\n"
                "void func_00560150(ppu_context* ctx); /* external */\n"
                "/* comment cites func_0041CF98 from another title */\n")
            (rec / "ppu_recomp_000.cpp").write_text(
                "struct ppu_context {};\n"
                "void func_00010230(ppu_context* ctx) { (void)ctx; }\n"
                "void caller(ppu_context* ctx) { func_0055F05C(ctx); }\n")
            srcs = pipeline._guest_sources(rec, root / "spu", root)
            halt = srcs[-1]
            self.assertEqual(halt.name, "ps3native_halt_stubs.cpp")
            text = halt.read_text(encoding="utf-8")
            # missing funcs stubbed as traps, defined/comment ones not
            self.assertIn("void func_0055F05C(ppu_context*)", text)
            self.assertIn("void func_00560150(ppu_context*)", text)
            self.assertNotIn("void func_00010230(ppu_context*)", text)
            self.assertNotIn("func_0041CF98", text)
            self.assertIn("abort();", text)
            self.assertIn("0x0055F05C", text)
            # cache-stable: unchanged missing set -> no rewrite
            mtime = halt.stat().st_mtime
            pipeline._guest_sources(rec, root / "spu", root)
            self.assertEqual(halt.stat().st_mtime, mtime)
            # defining the func later removes its stub (content change)
            with (rec / "ppu_recomp_000.cpp").open("a") as fh:
                fh.write("void func_0055F05C(ppu_context* ctx) {}\n")
            pipeline._guest_sources(rec, root / "spu", root)
            self.assertNotIn("void func_0055F05C(ppu_context*)",
                             halt.read_text(encoding="utf-8"))


class EntryShimBootTests(unittest.TestCase):
    """Boot/present fixes: proven env before registration, guest
    state ABI for the shell poll, 256MB guest stack, heartbeat
    presented/draws, async entry return. Entry returns 0 while
    booting -- the shell must not read that as finished."""

    @classmethod
    def setUpClass(cls):
        cls.shim = pipeline.entry_shim()

    def test_env_set_before_registration(self):
        # Both knobs are lazily cached upstream on first read, so
        # setenv after registration would silently not apply.
        for knob in ("SPU_INTERP_UNLIFTED", "GCM_HANDLER_THREAD"):
            self.assertIn(f'setenv("{knob}", "1", 1);', self.shim)
        env_at = self.shim.index('setenv("SPU_INTERP_UNLIFTED"')
        for registration in ("ppu_recomp_register();",
                             "ppu_hle_init();",
                             "lv2_init_syscalls();",
                             "ps3native_bles00758_spu_register_all();"):
            self.assertLess(env_at, self.shim.index(registration),
                            registration)
        self.assertIn("SPU_INTERP_UNLIFTED=1 GCM_HANDLER_THREAD=1",
                      self.shim)  # logged

    def test_guest_state_abi(self):
        for symbol in ("int ps3native_guest_state(void)",
                       "unsigned ps3native_guest_flips(void)",
                       "const char *ps3native_guest_last_hle(void)",
                       "int ps3native_guest_rc(void)"):
            self.assertIn(symbol, self.shim)
        # 0 idle / 1 running / 2 exited, rc set before done.
        self.assertIn("if (s_guest_done) return 2;", self.shim)
        self.assertIn("if (s_guest_running) return 1;", self.shim)
        self.assertIn("return cellGcm_flip_request_count();", self.shim)
        self.assertIn("g_last_hle_name ? g_last_hle_name : \"\"",
                      self.shim)

    def test_guest_stack_256mb_and_async_return(self):
        self.assertIn("256u * 1024 * 1024", self.shim)
        self.assertNotIn("64u * 1024 * 1024", self.shim)
        self.assertIn("entry returning 0 (async; guest state=running)",
                      self.shim)

    def test_heartbeat_presented_draws(self):
        self.assertIn("presented=%llu draws=%llu", self.shim)
        self.assertIn("ps3native_guest_presented()", self.shim)
        self.assertIn("ps3native_guest_draws()", self.shim)

    @unittest.skipUnless(shutil.which("clang"), "clang not installed")
    def test_entry_shim_arm64_ios_compile(self):
        # Same target/stub shape as the guest build; no Apple SDK.
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "ps3native_entry.c"
            src.write_text(self.shim)
            obj = Path(tmp) / "entry.o"
            result = subprocess.run(
                ["clang", "-target", "arm64-apple-ios17.0", "-O1",
                 "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra",
                 f"-I{ROOT / 'app' / 'stubs' / 'include'}",
                 "-D_GNU_SOURCE", "-c", str(src), "-o", str(obj)],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertGreater(obj.stat().st_size, 0)


class GuestLoaderBootTests(unittest.TestCase):
    """Shell side: poll guest state 1s, .running until exited,
    boot status (flips/lastHLE/state) published for the UI. No
    swiftc here, so pin the source contract like the log tests."""

    @classmethod
    def setUpClass(cls):
        cls.swift = (ROOT / "templates" / "ios-app"
                     / "GuestLoader.swift").read_text()

    def test_state_abi_attached(self):
        for symbol in ("ps3native_guest_state", "ps3native_guest_flips",
                       "ps3native_guest_last_hle", "ps3native_guest_rc"):
            self.assertIn(f'dlsym(handle, "{symbol}")', self.swift)

    def test_running_until_exited_poll_1s(self):
        self.assertIn("case exited(Int32)", self.swift)
        self.assertIn("Timer.scheduledTimer(withTimeInterval: 1.0",
                      self.swift)
        # Entry 0 (async) keeps .running + starts the poll; the old
        # unconditional .entryRan on return is gone from play().
        self.assertIn("handleEntryReturn(code, generation: generation)",
                      self.swift)
        self.assertIn("status = .running", self.swift)
        self.assertIn("finishExited(rc:", self.swift)
        self.assertNotIn("self?.status = .entryRan(code)", self.swift)

    def test_boot_status_published(self):
        for published in ("@Published private(set) var bootStatusText",
                          "@Published private(set) var guestState",
                          "@Published private(set) var guestFlips",
                          "@Published private(set) var guestLastHLE"):
            self.assertIn(published, self.swift)
        self.assertIn("flips \\(guestFlips)", self.swift)
        self.assertIn("last HLE", self.swift)

    def test_poll_stopped_before_dlclose(self):
        unload = self.swift[self.swift.index("func unload()"):]
        self.assertLess(unload.index("stopPolling()"),
                        unload.index("dlclose(handle)"))


def make_shell_ipa(path: Path, guest: bytes | None = None) -> None:
    """Synthetic unsigned shell IPA like the macOS CI artifact."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Payload/", b"")
        z.writestr("Payload/PS3Native.app/", b"")
        info = zipfile.ZipInfo("Payload/PS3Native.app/PS3Native")
        info.external_attr = 0o755 << 16
        info.create_system = 3
        z.writestr(info, b"\xcf\xfa\xed\xfeshell-binary")
        import plistlib as _pl
        z.writestr("Payload/PS3Native.app/Info.plist", _pl.dumps({
            "CFBundleExecutable": "PS3Native",
            "CFBundleIdentifier": "com.banana.ps3native.shell",
            "CFBundleName": "PS3Native"}))
        if guest is not None:
            z.writestr("Payload/PS3Native.app/guest.dylib", guest)
        z.writestr("iTunesMetadata.plist", b"drop-me")
        z.writestr("__MACOSX/._junk", b"drop-me-too")


class IpaPackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.guest = self.base / "guest.dylib"
        self.guest.write_bytes(b"\xcf\xfa\xed\xfeguest-bytes" * 100)
        self.out = self.base / "output"
        self.out.mkdir()
        self.logs: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_package_inserts_guest_preserving_order_and_perms(self):
        shell = self.base / "shell.ipa"
        make_shell_ipa(shell)
        ipa = pipeline._package_ipa(shell, self.guest, self.out,
                                    "BLES00758", self.logs.append)
        self.assertEqual(ipa.name, "BLES00758.ipa")
        with zipfile.ZipFile(ipa) as z:
            names = z.namelist()
            self.assertEqual(names, [
                "Payload/", "Payload/PS3Native.app/",
                "Payload/PS3Native.app/PS3Native",
                "Payload/PS3Native.app/Info.plist",
                "Payload/PS3Native.app/guest.dylib"])
            self.assertEqual(z.read("Payload/PS3Native.app/guest.dylib"),
                             self.guest.read_bytes())
            binary = z.getinfo("Payload/PS3Native.app/PS3Native")
            self.assertEqual(binary.external_attr >> 16, 0o755)
        self.assertIn("[package] IPA:", "\n".join(self.logs))

    def test_package_replaces_existing_guest_in_place(self):
        shell = self.base / "shell.ipa"
        make_shell_ipa(shell, guest=b"old-guest")
        ipa = pipeline._package_ipa(shell, self.guest, self.out,
                                    "BLES00758", self.logs.append)
        with zipfile.ZipFile(ipa) as z:
            names = z.namelist()
            self.assertEqual(names.count(
                "Payload/PS3Native.app/guest.dylib"), 1)
            self.assertEqual(z.read("Payload/PS3Native.app/guest.dylib"),
                             self.guest.read_bytes())

    def test_package_rejects_shell_without_app(self):
        shell = self.base / "shell.ipa"
        with zipfile.ZipFile(shell, "w") as z:
            z.writestr("readme.txt", b"not an ipa")
        with self.assertRaises(ValueError):
            pipeline._package_ipa(shell, self.guest, self.out,
                                  "BLES00758", self.logs.append)
        self.assertFalse((self.out / "BLES00758.ipa").exists())

    @unittest.skipUnless(guest_build.doctor()["ready"], "LLVM not installed")
    def test_full_pipeline_with_shell_produces_ipa_and_data(self):
        base = self.base
        iso = base / "bakugan.iso"
        make_iso(iso)
        profile = base / "profile.json"
        make_profile(profile)
        shell = base / "PS3Native-shell.ipa"
        make_shell_ipa(shell)
        logs: list[str] = []
        manifest = pipeline.build_game(
            iso, profile, base / "work", base / "output",
            log=logs.append, ps3recomp=make_fake_ps3recomp(base / "ps3recomp"),
            shell_ipa=shell)
        title_out = base / "output" / "BLES00758"
        self.assertEqual(manifest["ipa"], "BLES00758.ipa")
        self.assertGreater(manifest["ipaBytes"], 0)
        self.assertTrue((title_out / "data/PS3_GAME").is_dir())
        with zipfile.ZipFile(title_out / manifest["ipa"]) as z:
            self.assertEqual(
                z.read("Payload/PS3Native.app/guest.dylib"),
                (title_out / "guest.dylib").read_bytes())
        install = (title_out / "INSTALL.txt").read_text()
        self.assertIn("Sign BLES00758.ipa", install)
        self.assertIn("CONTENTS of the data folder", install)
        # Corrupt shell on rerun: warning, guest+data kept, stale IPA gone.
        shell.write_bytes(b"not a zip")
        logs.clear()
        manifest = pipeline.build_game(
            iso, profile, base / "work", base / "output",
            log=logs.append, ps3recomp=base / "ps3recomp",
            shell_ipa=shell)
        self.assertIsNone(manifest["ipa"])
        self.assertIn("ipaError", manifest)
        self.assertFalse((title_out / "BLES00758.ipa").exists())
        self.assertTrue((title_out / "guest.dylib").is_file())
        self.assertIn("WARNING: could not package IPA", "\n".join(logs))


class GameIdentityTests(unittest.TestCase):
    def test_ipa_filename_from_game_title(self):
        self.assertEqual(
            pipeline.ipa_filename("Bakugan Battle Brawlers", "BLES00758"),
            "Bakugan-Battle-Brawlers.ipa")
        self.assertEqual(pipeline.ipa_filename("", "BLES00758"),
                         "BLES00758.ipa")

    def test_package_game_name_and_icons(self):
        import plistlib as _plist
        import png_icon
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            guest = base / "guest.dylib"; guest.write_bytes(b"g" * 64)
            out = base / "out"; out.mkdir()
            shell = base / "shell.ipa"; make_shell_ipa(shell)
            icon = png_icon.encode_png_rgb(
                4, 2, bytes([255, 0, 0] * 8))
            ipa = pipeline._package_ipa(
                shell, guest, out, "BLES00758", lambda m: None,
                game_title="Bakugan Battle Brawlers", icon_png=icon)
            self.assertEqual(ipa.name, "Bakugan-Battle-Brawlers.ipa")
            with zipfile.ZipFile(ipa) as z:
                names = z.namelist()
                for size in png_icon.ICON_SIZES:
                    entry = f"Payload/PS3Native.app/AppIcon{size}.png"
                    self.assertIn(entry, names)
                    w, h, _ = png_icon.decode_png(z.read(entry))
                    self.assertEqual((w, h), (size, size))
                plist = _plist.loads(
                    z.read("Payload/PS3Native.app/Info.plist"))
                self.assertEqual(plist["CFBundleDisplayName"],
                                 "Bakugan Battle Brawlers")
                self.assertEqual(plist["CFBundleIdentifier"],
                                 "com.banana.ps3native.bles00758")
                self.assertEqual(
                    plist["CFBundleIcons"]["CFBundlePrimaryIcon"]
                    ["CFBundleIconFiles"],
                    [f"AppIcon{s}" for s in png_icon.ICON_SIZES])
