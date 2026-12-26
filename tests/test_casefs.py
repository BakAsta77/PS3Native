"""Case-insensitive guest path resolution (D00.BIN vs d00.bin)."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import pipeline  # noqa: E402
import runtime_link  # noqa: E402

HARNESS = r"""
#include <stdio.h>
#include <string.h>
#include "guest_casefs.h"
static int check(const char* in, const char* want) {
    char buf[1024]; snprintf(buf, sizeof buf, "%s", in);
    ps3native_case_resolve(buf, sizeof buf);
    if (strcmp(buf, want)) { printf("FAIL %s -> %s want %s\n", in, buf, want); return 1; }
    printf("ok %s -> %s\n", in, buf); return 0;
}
int main(int argc, char** argv) {
    char p[1024]; int rc = 0;
    snprintf(p, sizeof p, "%s/PS3_GAME/USRDIR/d00.bin", argv[1]);
    char w[1024]; snprintf(w, sizeof w, "%s/PS3_GAME/USRDIR/D00.BIN", argv[1]);
    rc |= check(p, w);
    snprintf(p, sizeof p, "%s/ps3_game/usrdir/sound/amb_ear.past", argv[1]);
    snprintf(w, sizeof w, "%s/PS3_GAME/USRDIR/SOUND/AMB_EAR.PAST", argv[1]);
    rc |= check(p, w);
    /* exact path untouched */
    rc |= check(w, w);
    /* creation path: parent casing fixed, new name kept */
    snprintf(p, sizeof p, "%s/ps3_game/usrdir/new_save.dat", argv[1]);
    snprintf(w, sizeof w, "%s/PS3_GAME/USRDIR/new_save.dat", argv[1]);
    rc |= check(p, w);
    /* truly missing intermediate: unchanged */
    snprintf(p, sizeof p, "%s/NOPE/x.bin", argv[1]);
    rc |= check(p, p);
    /* cache: second resolve same answer */
    snprintf(p, sizeof p, "%s/PS3_GAME/USRDIR/d00.bin", argv[1]);
    snprintf(w, sizeof w, "%s/PS3_GAME/USRDIR/D00.BIN", argv[1]);
    rc |= check(p, w);
    return rc;
}
"""


class CaseFsTest(unittest.TestCase):
    def test_resolver_harness(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            usr = base / "PS3_GAME" / "USRDIR"
            (usr / "SOUND").mkdir(parents=True)
            (usr / "D00.BIN").write_bytes(b"x")
            (usr / "SOUND" / "AMB_EAR.PAST").write_bytes(b"x")
            src = base / "harness.c"
            src.write_text(HARNESS)
            exe = base / "harness"
            subprocess.run(
                ["cc", "-Wall", "-Wextra", "-I", str(ROOT / "app"),
                 str(src), str(ROOT / "app" / "guest_casefs.c"),
                 "-o", str(exe)], check=True)
            out = subprocess.run([str(exe), str(base)],
                                 capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertIn("[casefs]", out.stderr)

    def test_patched_sys_fs_anchor_and_wrapper(self):
        original = ('#include "../memory/vm.h"\n'
                    'void ps3_vfs_ps3game_fallback(char* path, size_t cap)\n'
                    '{\n}\n')
        text = pipeline.patched_sys_fs_text(
            original, Path("/tools/runtime/syscalls"))
        self.assertIn("ps3_vfs_ps3game_fallback_orig", text)
        self.assertIn("ps3native_case_resolve(path, cap)", text)
        self.assertIn("/tools/runtime/memory/vm.h", text)
        with self.assertRaises(pipeline.PipelineBlocked):
            pipeline.patched_sys_fs_text("no anchor", Path("/x"))

    def test_casefs_in_runtime_sources(self):
        self.assertTrue(runtime_link.CASEFS_SOURCE.is_file())
        self.assertEqual(runtime_link.CASEFS_SOURCE.name,
                         "guest_casefs.c")


if __name__ == "__main__":
    unittest.main()
