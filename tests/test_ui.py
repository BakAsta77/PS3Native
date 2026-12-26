"""Stage-parsing tests for the GUI redesign. Pure functions only:
importing ps3native_app must not create a Tk window (gui() is only
called from run_cli with no CLI args), so no display is needed."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "app"))
import ps3native_app as app


class ParseStageTests(unittest.TestCase):
    def test_stage_prefixes(self):
        for stage in app.STAGES:
            self.assertEqual(app.parse_stage(f"[{stage}] doing things"),
                             stage)

    def test_non_stage_lines(self):
        self.assertIsNone(app.parse_stage("Welcome."))
        self.assertIsNone(app.parse_stage("[unknown] hi"))
        self.assertIsNone(app.parse_stage("$ clang -c x.c"))


class ClassifyTests(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(app.classify_line("BLOCKED: no decryptor"),
                         "blocked")
        self.assertEqual(app.classify_line("ERROR: boom"), "error")
        self.assertEqual(app.classify_line("Build complete: BLES00758"),
                         "success")
        self.assertEqual(app.classify_line("[package] done: out"),
                         "success")
        self.assertEqual(app.classify_line("$ clang -c x.c"), "command")
        self.assertEqual(app.classify_line("[lift] lifting…"), "stage")
        self.assertEqual(app.classify_line("plain text"), "info")


class TrackerTests(unittest.TestCase):
    def test_happy_path(self):
        t = app.StageTracker()
        t.feed("[inspect] game.iso")
        self.assertEqual(t.states["inspect"], "active")
        t.feed("[inspect] BLES00758, 8262 files in ISO")
        t.feed("[extract] extracting ISO…")
        self.assertEqual(t.states["inspect"], "done")
        self.assertEqual(t.states["extract"], "active")
        t.feed("[extract] 8262 files, 3.23 GiB")
        self.assertEqual(t.states["extract"], "done")
        t.feed("[verify] profile executable hash(es) match")
        self.assertEqual(t.states["verify"], "done")
        t.feed("[decrypt] running self.mjs via node…")
        self.assertEqual(t.states["decrypt"], "active")
        t.feed("[decrypt] EBOOT.elf ready")
        t.feed("[lift] lifting PPU/SPU (this takes a while)…")
        self.assertEqual(t.states["lift"], "active")
        t.feed("[lift] 23 guest source file(s)")
        t.feed("[compile] 23 source(s), serial (low memory)…")
        self.assertEqual(t.states["compile"], "active")
        t.feed("[package] done: output/BLES00758")
        self.assertTrue(all(s == "done" for s in t.states.values()))

    def test_resume_skips_mark_done(self):
        t = app.StageTracker()
        t.feed("[extract] already done, skipping")
        self.assertEqual(t.states["inspect"], "done")
        self.assertEqual(t.states["extract"], "done")
        t.feed("[compile] guest.dylib up to date, skipping")
        self.assertEqual(t.states["lift"], "done")
        self.assertEqual(t.states["compile"], "done")
        self.assertEqual(t.states["package"], "pending")

    def test_blocked_marks_current_stage(self):
        t = app.StageTracker()
        t.feed("[inspect] game.iso")
        t.feed("[extract] extracting ISO…")
        t.feed("[extract] 8262 files, 3.23 GiB")
        t.feed("[verify] profile executable hash(es) match")
        t.feed("BLOCKED: EBOOT.BIN is an encrypted SELF…")
        self.assertEqual(t.states["verify"], "done")
        # decrypt never logged; blocker blames first unfinished stage
        # only when nothing is current -- here verify was last current.
        self.assertIn("blocked", t.states.values())

    def test_error_marks_active_stage(self):
        t = app.StageTracker()
        t.feed("[lift] lifting PPU/SPU…")
        t.feed("ERROR: lifter died")
        self.assertEqual(t.states["lift"], "blocked")
        self.assertEqual(t.states["inspect"], "done")

    def test_reset(self):
        t = app.StageTracker()
        t.feed("[compile] 23 source(s), serial (low memory)…")
        t.reset()
        self.assertTrue(all(s == "pending" for s in t.states.values()))


class ToolStatusTests(unittest.TestCase):
    def test_shape(self):
        rows = app.tool_status()
        self.assertEqual([r[0] for r in rows],
                         ["Python", "clang", "lld", "Node"])
        self.assertTrue(rows[0][1])  # python always present


if __name__ == "__main__":
    unittest.main()


class NodeRenderTests(unittest.TestCase):
    def test_rows_shape_and_aa_edge(self):
        rows = app.render_node_rows("done", 0)
        self.assertEqual((len(rows), len(rows[0])),
                         (app._NODE_SIZE, app._NODE_SIZE))
        # Anti-aliasing: edge row must contain blended intermediate
        # colours, not only pure card/accent (aliased oval would).
        flat = {c for row in rows for c in row}
        self.assertGreater(len(flat), 4)
        self.assertIn(app.CARD, flat)

    def test_each_state_renders(self):
        for state in ("pending", "active", "done", "blocked"):
            rows = app.render_node_rows(state, 3, pulse_on=False)
            self.assertEqual(len(rows), app._NODE_SIZE)


class BackgroundTests(unittest.TestCase):
    def test_gradient_rows_shape_and_glow(self):
        rows = app.background_rows(60, 40)
        self.assertEqual((len(rows), len(rows[0])), (40, 60))
        # gold glow top-right brighter/warmer than top-left corner
        self.assertGreater(app._rgb(rows[0][-1])[0],
                           app._rgb(rows[0][0])[0])


class SceneTests(unittest.TestCase):
    def test_glow_shows_through_right_panel(self):
        # pipeline panel (over gold glow) much warmer than hero panel
        hero = app.scene_colour(200, 200)
        pipe = app.scene_colour(1050, 200)
        self.assertGreater(pipe[0], hero[0] + 30)

    def test_log_panel_near_uniform(self):
        left = app.scene_colour(200, 640)
        right = app.scene_colour(1100, 640)
        self.assertLess(abs(left[0] - right[0]), 16)

    def test_scene_rows_and_ppm_shape(self):
        rows = app.scene_rows(64, 40)
        self.assertEqual((len(rows), len(rows[0])), (40, 64))
        ppm = app.scene_ppm(64, 40)
        self.assertTrue(ppm.startswith(b"P6\n64 40\n255\n"))
        self.assertEqual(len(ppm), len(b"P6\n64 40\n255\n") + 64 * 40 * 3)

    def test_pill_rows_aa(self):
        rows = app.pill_rows(80, 38, None, "#8a7f6d",
                             lambda x, y: (20, 18, 22))
        self.assertEqual((len(rows), len(rows[0])), (38, 80))
        flat = {c for row in rows for c in row}
        self.assertGreater(len(flat), 4)  # AA edge blends


class LiquidGlassTests(unittest.TestCase):
    def test_specular_band_brighter_than_panel_face(self):
        # just inside hero top edge vs panel middle (same x)
        top = app.scene_colour(400, 92)
        face = app.scene_colour(400, 300)
        self.assertGreater(sum(top), sum(face))

    def test_inner_shadow_darkens_bottom(self):
        bottom = app.scene_colour(400, 496)
        face = app.scene_colour(400, 300)
        self.assertLess(sum(bottom), sum(face))

    def test_pill_sheen_and_specular(self):
        bg = lambda x, y: (20, 18, 22)
        plain = app.pill_rows(120, 40, "#e8b34b", "#e8b34b", bg)
        sheen = app.pill_rows(120, 40, "#e8b34b", "#e8b34b", bg,
                              sheen=0.5)
        self.assertNotEqual(plain, sheen)
        # top specular: upper interior lighter than lower interior
        self.assertGreater(sum(app._rgb(plain[4][60])),
                           sum(app._rgb(plain[36][60])))


class PerfTests(unittest.TestCase):
    def test_scene_disk_cache_roundtrip(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            first = app.scene_ppm_cached(64, 40, d)
            cached = list(Path(d).glob("scene-v*.ppm"))
            self.assertEqual(len(cached), 1)
            # corrupt-free second load returns identical bytes
            self.assertEqual(app.scene_ppm_cached(64, 40, d), first)
            # truncated cache is rejected and re-rendered
            cached[0].write_bytes(first[:20])
            self.assertEqual(app.scene_ppm_cached(64, 40, d), first)

    def test_pill_sheen_smooth_no_stripes(self):
        # adjacent columns inside pill must change gradually:
        # no vertical stripe banding (big jumps between neighbours)
        rows = app.pill_rows(330, 64, "#e8b34b", "#e8b34b",
                             lambda x, y: (20, 18, 22), sheen=0.5)
        for y in (16, 32, 48):
            vals = [sum(app._rgb(rows[y][x])) for x in range(40, 290)]
            jumps = [abs(b - a) for a, b in zip(vals, vals[1:])]
            self.assertLessEqual(max(jumps), 6)

    def test_pill_ppm_shape(self):
        ppm = app.pill_ppm(80, 38, "#e8b34b", "#e8b34b",
                           lambda x, y: (20, 18, 22))
        self.assertTrue(ppm.startswith(b"P6\n80 38\n255\n"))
        self.assertEqual(len(ppm),
                         len(b"P6\n80 38\n255\n") + 80 * 38 * 3)


class FullscreenLayoutTests(unittest.TestCase):
    def test_layout_fills_window_no_letterbox(self):
        for w, h in [(1280, 800), (1600, 900), (1920, 1080),
                     (1040, 650), (1200, 1000), (2560, 1080)]:
            scale, dw, dh, panels = app.compute_layout(w, h)
            self.assertAlmostEqual(dw * scale, w, places=4)
            self.assertAlmostEqual(dh * scale, h, places=4)
            # panels anchored to edges, hero/pipe never overlap
            self.assertEqual(panels["log"][2], dw - 42)
            self.assertLess(panels["hero"][2], panels["pipe"][0])
            self.assertGreater(panels["log"][3], panels["log"][1])
