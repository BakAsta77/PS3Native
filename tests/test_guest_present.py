"""Stage-3 present backend: host harness + arm64 iOS compile check.

The harness (tests/guest_present_harness.c) links the real
app/guest_present.c with upstream rsx_vertex_fetch.c /
rsx_texture_layout.c and drives the rsx_backend vtable against fake
guest memory: clear, DXT1 textured quad, indexed triangle, MVP
scaling, publish counter.  It needs the pinned ps3recomp checkout;
without it (builder CI) the compile checks skip rather than fail --
the selection tests in test_runtime_link.py still cover wiring.
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))
import runtime_link

ENGINE = Path(__file__).parent.parent
UPSTREAM = ENGINE.parent / "upstream" / "ps3recomp"
HAVE_UPSTREAM = (UPSTREAM / "libs" / "video" / "rsx_vertex_fetch.c").is_file()
HAVE_CLANG = shutil.which("clang") is not None


@unittest.skipUnless(HAVE_CLANG and HAVE_UPSTREAM,
                     "needs clang + pinned ps3recomp checkout")
class GuestPresentTests(unittest.TestCase):
    def test_present_source_wired(self):
        self.assertTrue(runtime_link.PRESENT_SOURCE.is_file())
        self.assertEqual(runtime_link.PRESENT_SOURCE.name,
                         "guest_present.c")
        header = ENGINE / "app" / "guest_present.h"
        text = header.read_text()
        for symbol in ("ps3native_present_init",
                       "ps3native_present_frame",
                       "ps3native_guest_frame_pixels",
                       "ps3native_guest_frame_counter",
                       "ps3native_guest_presented",
                       "ps3native_guest_draws"):
            self.assertIn(symbol, text)
        # Waiting frame + flip-publish contract (boot visibility):
        # init publishes dark slate; a clean flip does not advance
        # the counter (harness pins both). present_frame takes the
        # present lock, so init must unlock before calling it.
        source = runtime_link.PRESENT_SOURCE.read_text()
        self.assertIn("PRESENT_WAITING_ARGB 0xFF1B2431u", source)
        self.assertIn("s_p.dirty = 1;\n    present_unlock();\n"
                      "    ps3native_present_frame();", source)
        self.assertIn("if (!s_p.dirty)", source)

    def test_host_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "gp_harness"
            build = subprocess.run(
                ["clang", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 f"-I{ENGINE / 'app'}",
                 f"-I{UPSTREAM / 'include'}",
                 f"-I{UPSTREAM / 'libs' / 'video'}",
                 str(ENGINE / "tests" / "guest_present_harness.c"),
                 str(runtime_link.PRESENT_SOURCE),
                 str(UPSTREAM / "libs" / "video" / "rsx_vertex_fetch.c"),
                 str(UPSTREAM / "libs" / "video" / "rsx_texture_layout.c"),
                 "-o", str(exe)],
                capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0,
                             run.stdout + run.stderr)
            self.assertIn("all checks passed", run.stdout)

    def test_arm64_ios_compile(self):
        # Same target/flags shape as guest_build.compile_guest:
        # no Apple SDK, stub include dir + runtime include dirs.
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "guest_present.o"
            result = subprocess.run(
                ["clang", "-target", "arm64-apple-ios17.0", "-O1",
                 "-fno-exceptions", "-fno-rtti", "-w",
                 f"-I{runtime_link.STUB_INCLUDE_DIR}",
                 *[f"-I{d}" for d in
                   runtime_link.runtime_include_dirs(UPSTREAM)],
                 "-D_GNU_SOURCE", "-DPS3RECOMP_PAD_KEYBOARD_SDL=1",
                 "-c", str(runtime_link.PRESENT_SOURCE),
                 "-o", str(obj)],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertGreater(obj.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
