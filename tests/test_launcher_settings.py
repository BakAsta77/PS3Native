"""Static contract tests for the nxnative-style launcher Swift files.

No swiftc on this machine, so these pin the cross-boundary contract:
config JSON keys/values, defaults/labels, data-folder search paths,
the two-column landscape layout, fullscreen game view, orientation
request, and no hardcoded game name in the engine UI. They are not
a compile proof.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
SHELL = ROOT / "templates" / "ios-app"


def read(name):
    return (SHELL / name).read_text()


class LauncherSettingsContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = read("SettingsStore.swift")
        cls.info = read("GameInfo.swift")
        cls.content = read("ContentView.swift")
        cls.screen = read("GameScreenView.swift")
        cls.cmake = (ROOT / "CMakeLists.txt").read_text()

    def test_new_files_in_cmake(self):
        for name in ("SettingsStore.swift", "GameInfo.swift",
                     "SettingsView.swift", "GameScreenView.swift",
                     "ContentView.swift"):
            self.assertIn(f"templates/ios-app/{name}", self.cmake)

    def test_config_file_and_defaults_key(self):
        self.assertIn("ps3native-settings.json", self.store)
        self.assertIn("ps3native.launcherSettings.v1", self.store)
        self.assertIn(".documentDirectory", self.store)

    def test_json_schema_keys(self):
        for key in ("schemaVersion", "controlMode", "internalResolution",
                    "internalResolutionScale", "internalWidth",
                    "internalHeight", "upscaling", "fxaa", "sharpnessCAS",
                    "anisotropicFiltering", "colorProfile", "hdTextures"):
            self.assertIn(f"case {key}", self.store, key)

    def test_defaults_720p_touch_cas0_af1x(self):
        self.assertIn("internalResolution: InternalResolution = .p720",
                      self.store)
        self.assertIn("controlMode: ControlMode = .touch", self.store)
        # Reference defaults: sharpness 0%, AF 0 labelled 1x.
        self.assertIn("sharpnessCAS: Int = 0", self.store)
        self.assertIn("anisotropicFiltering: Int = 0", self.store)
        # Tolerant-decode fallbacks agree with the defaults.
        self.assertIn("forKey: .sharpnessCAS)) ?? nil ?? 0", self.store)
        self.assertIn("forKey: .anisotropicFiltering)) ?? nil ?? 0", self.store)
        self.assertIn("contains(af) ? af : 0", self.store)
        for preset in ('"540p"', '"720p"', '"1080p"', '"1440p"', '"2160p"'):
            self.assertIn(preset, self.store)

    def test_reference_labels(self):
        # '720p (1x)' style, ASCII x; standard colour reads Original
        # while its JSON raw value stays "standard".
        for label in ('"540p (0.75x)"', '"720p (1x)"', '"1080p (1.5x)"',
                      '"1440p (2x)"', '"2160p (3x)"'):
            self.assertIn(label, self.store, label)
        self.assertIn('case .standard: return "Original"', self.store)
        self.assertIn("case standard", self.store)
        self.assertIn("static func anisotropicLabel", self.store)
        self.assertIn('value == 0 ? "1x"', self.store)

    def test_option_values(self):
        for value in ("touch", "controller", "bilinear", "fsr",
                      "standard", "vivid", "warm", "cool"):
            self.assertIn(f"case {value}", self.store, value)
        self.assertIn("[0, 2, 4, 8, 16]", self.store)

    def test_game_data_search_paths_and_version(self):
        for path in ("game/PS3_GAME", "data/PS3_GAME", '"PS3_GAME"',
                     '"game"', '"data"'):
            self.assertIn(path, self.info, path)
        self.assertIn("PARAM.SFO", self.info)
        self.assertIn("ICON0.PNG", self.info)
        self.assertIn('"TITLE_ID"', self.info)
        # Version line comes from PARAM.SFO APP_VER.
        self.assertIn("var version: String?", self.info)
        self.assertIn('version: fields["APP_VER"]', self.info)
        self.assertIn("var versionText: String", self.info)
        self.assertIn('"Version \\($0)"', self.info)

    def test_no_hardcoded_game_name(self):
        for name, src in (("store", self.store), ("info", self.info),
                          ("content", self.content),
                          ("screen", self.screen)):
            self.assertNotRegex(src, r"(?i)bakugan|BLES\d", name)

    def test_left_column_reference(self):
        for label in ("Play", "Resume", "Control: ", "Share Log",
                      "Clear Log", "Reset", "game/PS3_GAME",
                      "versionText", "displayTitle"):
            self.assertIn(label, self.content, label)
        # Rounded-square game icon, white Play pill.
        self.assertIn("frame(width: 112, height: 112)", self.content)
        self.assertIn("cornerRadius: 24", self.content)
        self.assertIn("background(Color.white, in: Capsule())",
                      self.content)
        # Control row tap toggles Touch <-> Controller, persisted
        # through the store binding.
        self.assertIn("settingsStore.settings.controlMode =",
                      self.content)
        self.assertIn("? .controller : .touch", self.content)
        # Reset is confirmed, then goes through the store.
        self.assertIn("confirmationDialog", self.content)
        self.assertIn("settingsStore.reset()", self.content)

    def test_right_column_game_and_graphics(self):
        for label in ("Game & Graphics", "Internal Resolution",
                      "Upscaling", "Anti-Aliasing (FXAA)",
                      "Sharpness (CAS)", "Anisotropic Filtering",
                      "Color Profile", "HD Textures"):
            self.assertIn(label, self.content, label)
        # Every row wired to the persisted store.
        for binding in ("$settingsStore.settings.internalResolution",
                        "$settingsStore.settings.upscaling",
                        "$settingsStore.settings.fxaa",
                        "settingsStore.settings.sharpnessCAS",
                        "$settingsStore.settings.anisotropicFiltering",
                        "$settingsStore.settings.colorProfile",
                        "$settingsStore.settings.hdTextures"):
            self.assertIn(binding, self.content, binding)
        # Reference styling: black bg, #1c1c1e grouped rows,
        # separators, grey values, up/down chevron.
        self.assertIn("Color.black.ignoresSafeArea()", self.content)
        self.assertIn("28.0 / 255.0", self.content)   # 0x1c
        self.assertIn("30.0 / 255.0", self.content)   # 0x1e
        self.assertIn("chevron.up.chevron.down", self.content)
        self.assertIn("private var separator", self.content)
        self.assertIn('Text("\\(settingsStore.settings.sharpnessCAS)%")',
                      self.content)

    def test_old_launcher_panels_removed(self):
        for gone in ("proofPanel", "metalPanel", "inputPanel",
                     "devicePanel", "logPanel", "playPanel", "header",
                     "AudioProof", "MetalProofView", "SettingsView(",
                     "GlassSegmented", "glassPanel", "PHASE 0",
                     "PS3NATIVE", "synthetic", "heroImage"):
            self.assertNotIn(gone, self.content, gone)

    def test_landscape_request_and_portrait_fallback(self):
        self.assertIn("requestGeometryUpdate", self.content)
        self.assertIn(".iOS(interfaceOrientations: .landscape)",
                      self.content)
        self.assertIn("setNeedsUpdateOfSupportedInterfaceOrientations",
                      self.content)
        # Pre-iOS 16 fallback poke.
        self.assertIn("UIInterfaceOrientation.landscapeRight.rawValue",
                      self.content)
        # Landscape two columns; portrait stacked scroll.
        self.assertIn("geo.size.width > geo.size.height", self.content)
        self.assertIn("HStack(alignment: .top, spacing: 28)",
                      self.content)
        self.assertIn("leftColumn", self.content)
        self.assertIn("rightColumn", self.content)

    def test_fullscreen_game_view(self):
        # GameScreenView fills the screen; no card/header/padding.
        self.assertIn(".frame(maxWidth: .infinity, maxHeight: .infinity)",
                      self.screen)
        self.assertIn(".ignoresSafeArea()", self.screen)
        for gone in ("RoundedRectangle", ".padding(20)",
                     '"Game screen"', "Software RSX present"):
            # "Game screen" survives only as the a11y label.
            if gone == '"Game screen"':
                self.assertEqual(self.screen.count(gone), 1)
            else:
                self.assertNotIn(gone, self.screen, gone)
        # PLAY branch-swaps to fullscreen; launcher hidden.
        self.assertIn("if showingGame", self.content)
        self.assertIn("GameScreenView(guest: guest)", self.content)
        # Touch HUD only in touch mode while running.
        self.assertIn("TouchHUDView(bridge: guest.bridge,",
                      self.content)
        self.assertIn("settingsStore.settings.controlMode == .touch",
                      self.content)
        # Exit/settings corner button; guest keeps running; Resume
        # re-enters without calling the entry again.
        self.assertIn("gearshape.fill", self.content)
        self.assertIn("guest keeps running", self.content)
        self.assertIn("if guest.status == .running", self.content)
        # Small boot-status overlay from GuestLoader.
        self.assertIn("guest.bootStatusText", self.content)
        self.assertIn("allowsHitTesting(false)", self.content)
        # Load failure stays on the launcher with status shown.
        self.assertIn("Text(guest.statusText)", self.content)

    def test_touch_targets_at_least_44(self):
        heights = [int(h) for h in
                   re.findall(r"minHeight: (\d+)", self.content)]
        self.assertTrue(heights)
        # The 28pt boot pill is non-interactive overlay text.
        interactive = [h for h in heights if h != 28]
        self.assertTrue(all(h >= 44 for h in interactive), heights)
        self.assertIn("frame(width: 44, height: 44)",
                      self.content)  # gear exit, HUD A glass circle >=44

    def test_braces_balanced(self):
        for name, src in (("store", self.store), ("info", self.info),
                          ("content", self.content),
                          ("screen", self.screen)):
            stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', src)
            self.assertEqual(stripped.count("{"), stripped.count("}"), name)
            self.assertEqual(stripped.count("("), stripped.count(")"), name)


if __name__ == "__main__":
    unittest.main()
