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
    def test_cpu_mach_task_info(self):
        self.assertIn('MACH_TASK_BASIC_INFO', self.perf)
        self.assertIn('user_time', self.perf)
        self.assertIn('system_time', self.perf)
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
        self.assertIn('HStack(spacing: 10)', self.host)
        self.assertIn('glassDisc(diameter: 150)', self.host)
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
