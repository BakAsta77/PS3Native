import pathlib, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
def read(p): return (ROOT/p).read_text()
class PerfHudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.perf = read('templates/ios-app/PerfStats.swift')
        cls.content = read('templates/ios-app/ContentView.swift')
        cls.host = read('templates/ios-app/HostBridge.swift')
        cls.settings = read('templates/ios-app/SettingsStore.swift')
        cls.screen = read('templates/ios-app/GameScreenView.swift')
        cls.cmake = read('CMakeLists.txt')
    def test_perf_file_in_cmake(self):
        self.assertIn('PerfStats.swift', self.cmake)
    def test_fps_from_present_counter(self):
        self.assertIn('frameCounterValue', self.perf)
        self.assertIn('guestFlips', self.perf)  # fallback only
    def test_cpu_getrusage_not_mach_task_info(self):
        # mach_task_basic_info times read zero on iOS (CPU 0% bug)
        self.assertIn('getrusage(RUSAGE_SELF', self.perf)
        self.assertIn('ru_utime', self.perf)
        self.assertIn('ru_stime', self.perf)
        self.assertNotIn('task_info(mach_task_self_', self.perf)
    def test_gpu_honest_ms_not_utilization(self):
        self.assertIn('gpuEndTime', self.screen)
        self.assertIn('gpuStartTime', self.screen)
        self.assertIn('no public GPU', self.perf)
        self.assertIn('not silicon load', self.content)
        self.assertNotIn('gpuPercent', self.perf)
    def test_toggle_persisted_default_on(self):
        self.assertIn('showPerfOverlay: Bool = true', self.settings)
        self.assertIn('showPerfOverlay', self.settings.split('CodingKeys')[1])
        self.assertIn('"Performance Overlay"', self.content)
        self.assertIn('settings.showPerfOverlay', self.content)
    def test_pill_top_centre_labels(self):
        for label in ('"FPS"', '"CPU"', '"GPU"'):
            self.assertIn(label, self.perf)
        self.assertIn('PerfOverlayView()', self.content)
    def test_hud_a_layout(self):
        # side-by-side shoulder pills, glass dpad disc, coloured face
        self.assertIn('HStack(spacing: 8)', self.host)
        self.assertIn('glassDisc(diameter: 132)', self.host)
        self.assertIn('HUD A (approved mockup', self.host)
        for sym in ('25B3', '25CB', '00D7', '25A1'):
            self.assertIn(sym, self.host)
    def test_braces_balanced(self):
        for src in (self.perf, self.content, self.host):
            self.assertEqual(src.count('{'), src.count('}'))
if __name__ == '__main__':
    unittest.main()

class UniversalHudTests(unittest.TestCase):
    def test_no_game_specific_hud(self):
        for f in ('HostBridge.swift','PerfStats.swift','ContentView.swift'):
            src = read(f'templates/ios-app/{f}').lower()
            self.assertNotIn('bakugan', src, f)
            self.assertNotIn('bles00758', src, f)
    def test_per_game_accent_from_icon(self):
        info = read('templates/ios-app/GameInfo.swift')
        self.assertIn('accentColor', info)
        self.assertIn('CIAreaAverage', info)
        self.assertIn('accent: gameInfo.info.accentColor',
                      read('templates/ios-app/ContentView.swift'))


class HudSpreadGeometryTests(unittest.TestCase):
    """Mirror TouchHUDView/ContentView layout math; assert no
    overlaps on iPhone landscape sizes (safe-area coords)."""
    def boxes(self, w, h):
        scale = min(1.0, max(0.72, min(h/430, w/844)))
        li = ri = 10; ti = 8
        def box(cx, cy, bw, bh):
            return (cx-bw*scale/2, cy-bh*scale/2,
                    cx+bw*scale/2, cy+bh*scale/2)
        return {
            'shouldersL': box(li+74*scale, ti+25*scale, 148, 42),
            'shouldersR': box(w-ri-74*scale, ti+25*scale, 148, 42),
            'stats': box(w/2, ti+15, 190, 30),
            'gear': (w-18-44, 62, w-18, 62+44),
            'selectStart': box(w/2, h-30*scale, 156, 32),
            'dpad': box(li+70*scale, h-86*scale, 132, 132),
            'stickL': box(li+222*scale, h-80*scale, 118, 118),
            'stickR': box(w-ri-234*scale, h-76*scale, 112, 112),
            'face': box(w-ri-74*scale, h-132*scale, 156, 156),
        }
    def test_no_overlaps_iphone_landscape(self):
        for w, h in ((844, 390), (932, 430), (667, 375), (852, 393)):
            b = self.boxes(w, h)
            names = list(b)
            for i, a in enumerate(names):
                for c in names[i+1:]:
                    x1, y1, x2, y2 = b[a]; x3, y3, x4, y4 = b[c]
                    overlap = x1 < x4 and x3 < x2 and y1 < y4 and y3 < y2
                    self.assertFalse(overlap, f'{w}x{h}: {a} x {c}')
    def test_hud_inside_safe_area(self):
        content = read('templates/ios-app/ContentView.swift')
        hud = content.split('TouchHUDView(bridge:')[1].split(')')[0]
        self.assertNotIn('ignoresSafeArea', hud)
