import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "builder"))
import cancel as cancel_mod  # noqa: E402
import guest_build  # noqa: E402
import ps3native_app as app  # noqa: E402
from cancel import BuildCancelled, CancelToken  # noqa: E402


class CancelTests(unittest.TestCase):
    def test_token_run_kills_sleeping_child(self):
        token = CancelToken()
        threading.Timer(0.2, token.cancel).start()
        t0 = time.monotonic()
        with self.assertRaises(BuildCancelled):
            token.run([sys.executable, "-c",
                       "import time; time.sleep(30)"])
        self.assertLess(time.monotonic() - t0, 5)

    def test_cancel_stops_fake_compile_and_resume_uses_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            count = Path(tmp) / "count.txt"
            clang = bindir / "clang"
            # chunk_0 fast (cached before cancel), rest sleep long
            clang.write_text(
                "#!/usr/bin/env python3\n"
                "import pathlib,sys,time\n"
                "sys.exit(print('fake clang 1')) if '--version' in sys.argv else None\n"
                f"pathlib.Path({str(count)!r}).open('a').write('x\\n')\n"
                "src=sys.argv[-3] if False else ' '.join(sys.argv)\n"
                "time.sleep(0.05 if 'chunk_0' in src else 30)\n"
                "out=sys.argv[sys.argv.index('-o')+1]\n"
                "pathlib.Path(out).write_bytes(b'obj')\n")
            lld = bindir / "ld64.lld"
            lld.write_text(
                "#!/usr/bin/env python3\n"
                "import pathlib,sys\n"
                "sys.exit(print('fake lld 1')) if '--version' in sys.argv else None\n"
                "out=sys.argv[sys.argv.index('-o')+1]\n"
                "pathlib.Path(out).write_bytes(b'dylib')\n")
            clang.chmod(0o755)
            lld.chmod(0o755)
            srcs = []
            for i in range(4):
                s = Path(tmp) / f"chunk_{i}.cpp"
                s.write_text("int x;")
                srcs.append(s)
            orig = guest_build.doctor
            guest_build.doctor = lambda: {
                "ready": True, "hint": None,
                "clang": str(clang), "lld": str(lld)}
            logs = []
            token = CancelToken()
            threading.Timer(0.6, token.cancel).start()
            try:
                t0 = time.monotonic()
                with self.assertRaises(BuildCancelled):
                    guest_build.compile_guest(
                        srcs, Path(tmp) / "guest.dylib", jobs=2,
                        log=logs.append, cancel_token=token)
                self.assertLess(time.monotonic() - t0, 10)
                # start + finish lines show current file
                self.assertTrue(any(
                    l.startswith("[compile] ▶ 1/4 chunk_0.cpp")
                    for l in logs), logs)
                self.assertTrue(any(
                    l.startswith("[compile] ✓ 1/4 chunk_0.cpp")
                    for l in logs), logs)
                # cached object preserved for resume
                obj0 = Path(tmp) / "obj" / "0000-chunk_0.o"
                self.assertTrue(obj0.is_file())
                before = count.read_text().count("x")
                # resume with fast clang: chunk_0 skipped from cache
                clang.write_text(
                    "#!/usr/bin/env python3\n"
                    "import pathlib,sys\n"
                    "sys.exit(print('fake clang 1')) if '--version' in sys.argv else None\n"
                    f"pathlib.Path({str(count)!r}).open('a')"
                    ".write('x\\n')\n"
                    "out=sys.argv[sys.argv.index('-o')+1]\n"
                    "pathlib.Path(out).write_bytes(b'obj')\n")
                clang.chmod(0o755)
                logs.clear()
                guest_build.compile_guest(
                    srcs, Path(tmp) / "guest.dylib", jobs=2,
                    log=logs.append, cancel_token=CancelToken())
                self.assertEqual(count.read_text().count("x") - before, 3)
                self.assertTrue(any("1 cached" in l for l in logs))
            finally:
                guest_build.doctor = orig

    def test_tracker_cancelled_state(self):
        tracker = app.StageTracker()
        tracker.feed("[compile] 18 source(s), -O1, 3 parallel job(s)")
        tracker.feed("[cancel] build cancelled by user")
        self.assertTrue(tracker.cancelled)
        self.assertEqual(tracker.states["compile"], "blocked")
        self.assertEqual(app.classify_line("[cancel] x"), "blocked")


if __name__ == "__main__":
    unittest.main()


class PerfTests(unittest.TestCase):
    def test_cached_ppm_disk_cache(self):
        import ps3native_app as app
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def render():
                calls.append(1)
                return b"P6\n2 1\n255\n" + bytes(6)
            a = app.cached_ppm("pill-test", render, cache_dir=Path(tmp))
            b = app.cached_ppm("pill-test", render, cache_dir=Path(tmp))
            self.assertEqual(a, b)
            self.assertEqual(len(calls), 1)  # second load from disk
            # corrupt cache re-renders
            next(Path(tmp).glob("*.ppm")).write_bytes(b"junk")
            app.cached_ppm("pill-test", render, cache_dir=Path(tmp))
            self.assertEqual(len(calls), 2)

    def test_compile_flags_fast(self):
        import inspect
        src = inspect.getsource(guest_build.compile_guest)
        for flag in ("-fno-exceptions", "-fno-rtti", '"-w"'):
            self.assertIn(flag, src)
