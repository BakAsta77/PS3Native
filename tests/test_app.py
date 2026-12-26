import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "app"))
import guest_build

class AppTests(unittest.TestCase):
    def test_stubs_exist(self):
        for s in guest_build.STUBS:
            self.assertTrue(s.is_file(), s)
    def test_doctor_shape(self):
        d = guest_build.doctor()
        self.assertIn("ready", d); self.assertIn("clang", d)

if __name__ == "__main__":
    unittest.main()


class FastCompileTests(unittest.TestCase):
    def _fake_tools(self, tmp):
        """Fake clang/lld scripts recording invocations."""
        import guest_build
        bindir = Path(tmp) / "bin"; bindir.mkdir()
        count = Path(tmp) / "count.txt"
        clang = bindir / "clang"
        clang.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib,sys,time\n"
            "sys.exit(print('fake clang 1.0')) if '--version' in sys.argv else None\n"
            f"pathlib.Path({str(count)!r}).open('a').write('x\\n')\n"
            "time.sleep(0.05)\n"
            "out=sys.argv[sys.argv.index('-o')+1]\n"
            "pathlib.Path(out).write_bytes(b'obj')\n")
        lld = bindir / "ld64.lld"
        lld.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib,sys\n"
            "sys.exit(print('fake lld 1.0')) if '--version' in sys.argv else None\n"
            "out=sys.argv[sys.argv.index('-o')+1]\n"
            "pathlib.Path(out).write_bytes(b'dylib')\n")
        clang.chmod(0o755); lld.chmod(0o755)
        return guest_build, count

    def test_parallel_and_cache(self):
        import tempfile, time
        with tempfile.TemporaryDirectory() as tmp:
            guest_build, count = self._fake_tools(tmp)
            srcs = []
            for i in range(6):
                s = Path(tmp) / f"chunk_{i}.cpp"; s.write_text("int x;")
                srcs.append(s)
            logs = []
            orig = guest_build.doctor
            guest_build.doctor = lambda: {"ready": True, "hint": None,
                "clang": str(Path(tmp) / "bin" / "clang"),
                "lld": str(Path(tmp) / "bin" / "ld64.lld")}
            try:
                t0 = time.monotonic()
                guest_build.compile_guest(srcs, Path(tmp) / "guest.dylib",
                                          jobs=6, log=logs.append)
                parallel_s = time.monotonic() - t0
                self.assertEqual(count.read_text().count("x"), 6)
                self.assertLess(parallel_s, 0.45)  # serial: 0.30 sleep + 6x startup
                self.assertTrue(any("6 parallel" in l for l in logs))
                self.assertTrue(any("[compile] \u2713 6/6" in l for l in logs))
                self.assertTrue(any("[compile] \u25b6 1/6 chunk_0.cpp" in l for l in logs))
                # second run: all cached, zero compiler invocations
                logs.clear()
                guest_build.compile_guest(srcs, Path(tmp) / "guest.dylib",
                                          jobs=6, log=logs.append)
                self.assertEqual(count.read_text().count("x"), 6)
                self.assertTrue(any("6 cached" in l for l in logs))
                # opt change invalidates cache
                guest_build.compile_guest(srcs, Path(tmp) / "guest.dylib",
                                          jobs=6, opt="-O2", log=logs.append)
                self.assertEqual(count.read_text().count("x"), 12)
            finally:
                guest_build.doctor = orig

    def test_auto_jobs_bounds(self):
        import guest_build
        self.assertGreaterEqual(guest_build.auto_jobs(), 1)
        self.assertLessEqual(guest_build.auto_jobs(), 8)
