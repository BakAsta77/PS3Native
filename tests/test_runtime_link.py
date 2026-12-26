import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))
import runtime_link


def make_tools_tree(root: Path) -> Path:
    """Synthetic ps3recomp checkout: every directory the selection
    requires, plus representative included/excluded files."""
    for lib in runtime_link.HLE_LIB_DIRS:
        (root / "libs" / lib).mkdir(parents=True)
    for rel in ("include", "runtime/diag", "runtime/ppu", "runtime/spu",
                "runtime/host", "runtime/platform", "runtime/memory",
                "runtime/syscalls", "runtime/prx",
                "third_party/at3_stub", "third_party/at3_standalone"):
        (root / rel).mkdir(parents=True, exist_ok=True)

    files = [
        # HLE libraries (recursive glob: nested file counts too)
        "libs/system/cellSysutil.c",
        "libs/input/cellPad.c",
        "libs/audio/cellAudio.c",
        "libs/network/sceNp.c",
        "libs/network/psnr/psnr.c",
        "libs/hardware/cellCamera.c",
        "libs/misc/osk_native.c",
        "libs/codec/ffmpeg_runtime.c",
        # video: null backend in, platform backends out
        "libs/video/cellGcmSys.c",
        "libs/video/rsx_null_backend.c",
        "libs/video/rsx_d3d12_backend.c",
        "libs/video/rsx_vulkan_backend.c",
        "libs/video/rsx_shader_spirv.cpp",
        "libs/video/rsx_metal_backend.m",
        "libs/video/rsx_shader_msl.cpp",       # explicit addition
        # runtime core
        "runtime/diag/yz_frontier_trace.c",
        "runtime/milestone.c",
        "runtime/memory/vm_watch.c",
        "runtime/syscalls/sys_mutex.c",
        "runtime/prx/prx_loader.c",
        "runtime/spu/spu_channels.c",
        "runtime/spu/spu_dispatch_mt.c",       # explicit addition
        "runtime/platform/win32_compat.c",     # POSIX impl: kept
        "runtime/platform/host_fiber_aarch64.c",
        "runtime/platform/host_fiber_aarch64.S",
        # per-game scaffold (explicit) vs other ppu files (excluded)
        "runtime/ppu/ppu_loader.cpp",
        "runtime/ppu/ppu_hle.cpp",
        "runtime/ppu/ppu_fs.cpp",
        "runtime/ppu/ppu_sysprx.cpp",
        "runtime/ppu/ppu_extra.cpp",
        # desktop host programs
        "runtime/host/host_main.c",
        "runtime/host/host_posix.c",
        "runtime/host/host_stubs.c",
        # ATRAC: stub in, LGPL decoder out
        "third_party/at3_stub/at3_stub.c",
        "third_party/at3_standalone/atrac.cpp",
        # test harnesses everywhere
        "libs/input/tests/test_pad_hotplug.c",
        "libs/video/tests/test_rsx_fifo.c",
        "runtime/spu/tests/test_spu_decode.c",
        "runtime/ppu/tests/test_loader.cpp",
        "runtime/platform/tests/test_win32_compat.c",
    ]
    # Create in reverse order: result order must not depend on it.
    for rel in reversed(files):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("/* synthetic */\n")
    return root


EXPECTED = [
    "libs/audio/cellAudio.c",
    "libs/codec/ffmpeg_runtime.c",
    "libs/hardware/cellCamera.c",
    "libs/input/cellPad.c",
    "libs/misc/osk_native.c",
    "libs/network/psnr/psnr.c",
    "libs/network/sceNp.c",
    "libs/system/cellSysutil.c",
    "libs/video/cellGcmSys.c",
    "libs/video/rsx_null_backend.c",
    "libs/video/rsx_shader_msl.cpp",
    "runtime/diag/yz_frontier_trace.c",
    "runtime/memory/vm_watch.c",
    "runtime/milestone.c",
    "runtime/platform/win32_compat.c",
    "runtime/ppu/ppu_fs.cpp",
    "runtime/ppu/ppu_hle.cpp",
    "runtime/ppu/ppu_loader.cpp",
    "runtime/ppu/ppu_sysprx.cpp",
    "runtime/prx/prx_loader.c",
    "runtime/spu/spu_channels.c",
    "runtime/spu/spu_dispatch_mt.c",
    "runtime/syscalls/sys_mutex.c",
    "third_party/at3_stub/at3_stub.c",
]


class RuntimeSourcesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_tools_tree(Path(self.tmp.name) / "ps3recomp")

    def tearDown(self):
        self.tmp.cleanup()

    def rel_sources(self):
        # Upstream sources only; our present backend is appended
        # last and lives outside the tools tree (checked separately).
        sources = runtime_link.runtime_sources(self.root)
        self.assertEqual(sources[-2], runtime_link.PRESENT_SOURCE)
        self.assertEqual(sources[-1], runtime_link.CASEFS_SOURCE)
        self.assertTrue(sources[-1].is_file())
        return [p.relative_to(self.root).as_posix()
                for p in sources[:-2]]

    def test_selection_and_sorted_order(self):
        self.assertEqual(self.rel_sources(), EXPECTED)
        self.assertEqual(EXPECTED, sorted(EXPECTED))

    def test_deterministic_and_unique(self):
        first = runtime_link.runtime_sources(self.root)
        second = runtime_link.runtime_sources(self.root)
        self.assertEqual(first, second)
        self.assertEqual(len(first), len(set(first)))

    def test_exclusions(self):
        rel = self.rel_sources()
        for excluded in (
                "libs/video/rsx_d3d12_backend.c",
                "libs/video/rsx_vulkan_backend.c",
                "libs/video/rsx_shader_spirv.cpp",
                "libs/video/rsx_metal_backend.m",
                "runtime/platform/host_fiber_aarch64.c",
                "runtime/host/host_main.c",
                "runtime/host/host_posix.c",
                "runtime/host/host_stubs.c",
                "runtime/ppu/ppu_extra.cpp",
                "third_party/at3_standalone/atrac.cpp"):
            self.assertNotIn(excluded, rel)
        self.assertFalse(any("tests" in Path(p).parts for p in rel))

    def test_win32_compat_kept(self):
        # Its body is #ifndef _WIN32: the POSIX implementation.
        self.assertIn("runtime/platform/win32_compat.c",
                      self.rel_sources())

    def test_with_shim_appends_our_sdl_shim(self):
        sources = runtime_link.runtime_sources_with_shim(self.root)
        self.assertEqual(sources[:-1],
                         runtime_link.runtime_sources(self.root))
        self.assertEqual(sources[-1], runtime_link.SDL_SHIM_SOURCE)
        self.assertTrue(sources[-1].is_file())

    def test_missing_root_raises_clear_error(self):
        missing = Path(self.tmp.name) / "nope"
        with self.assertRaises(FileNotFoundError) as ctx:
            runtime_link.runtime_sources(missing)
        self.assertIn(str(missing), str(ctx.exception))
        with self.assertRaises(FileNotFoundError):
            runtime_link.runtime_include_dirs(missing)

    def test_missing_lib_dir_raises(self):
        shutil.rmtree(self.root / "libs" / "hardware")
        with self.assertRaises(FileNotFoundError) as ctx:
            runtime_link.runtime_sources(self.root)
        self.assertIn("libs/hardware", str(ctx.exception))

    def test_missing_explicit_source_raises(self):
        (self.root / "runtime/spu/spu_dispatch_mt.c").unlink()
        with self.assertRaises(FileNotFoundError) as ctx:
            runtime_link.runtime_sources(self.root)
        self.assertIn("spu_dispatch_mt.c", str(ctx.exception))

    def test_include_dirs(self):
        dirs = runtime_link.runtime_include_dirs(self.root)
        self.assertEqual(dirs[0], runtime_link.STUB_INCLUDE_DIR)
        rel = [d.relative_to(self.root).as_posix() for d in dirs[1:]]
        self.assertEqual(rel[0], "include")
        for lib in runtime_link.HLE_LIB_DIRS:
            self.assertIn(f"libs/{lib}", rel)
        for extra in ("runtime/spu", "runtime/ppu", "runtime/memory",
                      "runtime/syscalls", "runtime/platform",
                      "runtime/diag", "runtime/prx", "runtime"):
            self.assertIn(extra, rel)
        self.assertEqual(len(dirs), len(set(dirs)))
        self.assertTrue(all(d.is_dir() for d in dirs))

    def test_defines(self):
        self.assertIn("_GNU_SOURCE", runtime_link.RUNTIME_DEFINES)
        # Routes cellPad keyboard off the macOS-only CGEvent path.
        self.assertIn("PS3RECOMP_PAD_KEYBOARD_SDL=1",
                      runtime_link.RUNTIME_DEFINES)
        # Stub-selecting defines must stay undefined.
        for define in runtime_link.RUNTIME_DEFINES:
            self.assertFalse(define.startswith(
                ("PS3RECOMP_HAVE_MSL_TRANSLATION",
                 "PS3RECOMP_FFMPEG_RUNTIME",
                 "PS3RECOMP_NATIVE_OSK",
                 "PS3RECOMP_RSX_VULKAN",
                 "PS3RECOMP_FIBER_HOST_AARCH64")), define)
        self.assertEqual(runtime_link.SPU_RUNTIME_DEFINES,
                         ["SPU_USE_DISPATCH_MT"])


class SdlShimTests(unittest.TestCase):
    def test_shim_files_exist(self):
        header = (runtime_link.STUB_INCLUDE_DIR / "SDL2" / "SDL.h")
        self.assertTrue(header.is_file())
        self.assertTrue(runtime_link.SDL_SHIM_SOURCE.is_file())

    @unittest.skipUnless(shutil.which("clang"), "clang not available")
    def test_shim_compiles_syntax_only_arm64_ios(self):
        # Same target/flags shape as guest_build.compile_guest, minus
        # optimisation: no Apple SDK, stub include dir only.
        result = subprocess.run(
            ["clang", "-target", "arm64-apple-ios17.0",
             "-fsyntax-only", "-Wall", "-Wextra", "-Werror",
             f"-I{runtime_link.STUB_INCLUDE_DIR}",
             str(runtime_link.SDL_SHIM_SOURCE)],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("clang"), "clang not available")
    def test_header_covers_cellpad_cellaudio_usage(self):
        # Consumer snippet mirroring the exact SDL usage patterns in
        # upstream libs/input/cellPad.c and libs/audio/cellAudio.c
        # (types, fields, enums, call shapes), syntax-checked for the
        # guest target in both C and C++.
        consumer = r"""
#include <SDL2/SDL.h>
static SDL_GameController *controllers[4];
static SDL_JoystickID ids[4] = {-1, -1, -1, -1};
static SDL_JoystickGUID guids[4];
static SDL_AudioDeviceID dev = 0;
int probe(void) {
    SDL_SetHint(SDL_HINT_GAMECONTROLLER_USE_BUTTON_LABELS, "0");
    SDL_SetHint(SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS, "1");
    if (SDL_WasInit(SDL_INIT_GAMECONTROLLER) == 0)
        SDL_InitSubSystem(SDL_INIT_GAMECONTROLLER);
    if (SDL_WasInit(SDL_INIT_AUDIO) == 0 &&
        SDL_InitSubSystem(SDL_INIT_AUDIO) < 0)
        return -1;
    SDL_AudioSpec want, have;
    want.freq = 48000; want.format = AUDIO_F32SYS; want.channels = 2;
    want.samples = 256; want.callback = NULL;
    dev = SDL_OpenAudioDevice(NULL, 0, &want, &have, 0);
    if (dev == 0) { (void)SDL_GetError(); }
    SDL_PauseAudioDevice(dev, 0);
    (void)SDL_QueueAudio(dev, &want, 8);
    (void)SDL_GetQueuedAudioSize(dev);
    SDL_CloseAudioDevice(dev);
    SDL_Delay(1);
    int n = SDL_NumJoysticks();
    for (int i = 0; i < n; i++) {
        if (!SDL_IsGameController(i)) continue;
        ids[0] = SDL_JoystickGetDeviceInstanceID(i);
        guids[0] = SDL_JoystickGetDeviceGUID(i);
        controllers[0] = SDL_GameControllerOpen(i);
    }
    SDL_Event ev[32]; int got;
    while ((got = SDL_PeepEvents(ev, 32, SDL_GETEVENT,
              SDL_JOYAXISMOTION, SDL_JOYAXISMOTION + 0xFF)) > 0)
        for (int i = 0; i < got; i++)
            if (ev[i].type == SDL_JOYDEVICEADDED ||
                ev[i].type == SDL_JOYDEVICEREMOVED ||
                ev[i].type == SDL_CONTROLLERDEVICEADDED ||
                ev[i].type == SDL_CONTROLLERDEVICEREMOVED) return 1;
    SDL_GameControllerUpdate();
    SDL_GameController *gc = controllers[0];
    if (gc && SDL_GameControllerGetAttached(gc)) {
        (void)SDL_GameControllerName(gc);
        (void)SDL_GameControllerHasRumble(gc);
        (void)SDL_GameControllerRumble(gc, 0, 0, 0);
        (void)SDL_GameControllerGetButton(gc, SDL_CONTROLLER_BUTTON_A);
        (void)SDL_GameControllerGetButton(gc, SDL_CONTROLLER_BUTTON_BACK);
        (void)SDL_GameControllerGetButton(gc,
                  SDL_CONTROLLER_BUTTON_DPAD_UP);
        (void)SDL_GameControllerGetAxis(gc, SDL_CONTROLLER_AXIS_LEFTX);
        (void)SDL_GameControllerGetAxis(gc,
                  SDL_CONTROLLER_AXIS_TRIGGERLEFT);
        SDL_GameControllerClose(gc);
    }
    if (SDL_GetKeyboardFocus() != NULL)
        return SDL_GetKeyboardState(NULL)[SDL_SCANCODE_UP] != 0;
    return SDL_GetKeyboardState(NULL)[SDL_SCANCODE_RETURN] +
           SDL_GetKeyboardState(NULL)[SDL_SCANCODE_1];
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "consumer.c"
            src.write_text(consumer)
            for lang in ("c", "c++"):
                result = subprocess.run(
                    ["clang", "-target", "arm64-apple-ios17.0",
                     "-x", lang, "-fsyntax-only",
                     "-Wall", "-Wextra", "-Werror",
                     f"-I{runtime_link.STUB_INCLUDE_DIR}", str(src)],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 0,
                                 f"{lang}: {result.stderr}")


if __name__ == "__main__":
    unittest.main()
