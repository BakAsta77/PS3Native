"""Static contract tests for the launcher settings Swift files.

No swiftc on this machine, so these pin the cross-boundary contract
the guest wiring depends on: config JSON keys/values, defaults,
data-folder search paths, CMake inclusion, and no hardcoded game
name in the engine UI. They are not a compile proof.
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
        cls.view = read("SettingsView.swift")
        cls.content = read("ContentView.swift")
        cls.cmake = (ROOT / "CMakeLists.txt").read_text()

    def test_new_files_in_cmake(self):
        for name in ("SettingsStore.swift", "GameInfo.swift",
                     "SettingsView.swift"):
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

    def test_defaults_720p_touch(self):
        self.assertIn("internalResolution: InternalResolution = .p720",
                      self.store)
        self.assertIn("controlMode: ControlMode = .touch", self.store)
        for preset in ('"540p"', '"720p"', '"1080p"', '"1440p"', '"2160p"'):
            self.assertIn(preset, self.store)

    def test_option_values(self):
        for value in ("touch", "controller", "bilinear", "fsr",
                      "standard", "vivid", "warm", "cool"):
            self.assertIn(f"case {value}", self.store, value)
        self.assertIn("[0, 2, 4, 8, 16]", self.store)

    def test_game_data_search_paths(self):
        for path in ("game/PS3_GAME", "data/PS3_GAME", '"PS3_GAME"',
                     '"game"', '"data"'):
            self.assertIn(path, self.info, path)
        self.assertIn("PARAM.SFO", self.info)
        self.assertIn("ICON0.PNG", self.info)
        self.assertIn('"TITLE_ID"', self.info)

    def test_no_hardcoded_game_name(self):
        for name, src in (("store", self.store), ("info", self.info),
                          ("view", self.view), ("content", self.content)):
            self.assertNotRegex(src, r"(?i)bakugan|BLES\d", name)

    def test_settings_ui_covers_requirements(self):
        for label in ("Internal Resolution", "Upscaling", "FXAA",
                      "Sharpness (CAS)", "Anisotropic Filtering",
                      "Color Profile", "HD Textures",
                      "Reset Settings to Defaults"):
            self.assertIn(label, self.view, label)
        self.assertIn("confirmationDialog", self.view)
        for label in ("Share Log", "Clear Log", "Settings", "PLAY"):
            self.assertIn(label, self.content, label)

    def test_touch_targets_at_least_44(self):
        # Settings controls all >=44. ContentView also has a 32pt
        # non-interactive info row (pre-existing), so it is excluded.
        heights = [int(h) for h in re.findall(r"minHeight: (\d+)", self.view)]
        self.assertTrue(heights)
        self.assertTrue(all(h >= 44 for h in heights), heights)
        self.assertIn("minHeight: 84", self.content)  # PLAY

    def test_braces_balanced(self):
        for name, src in (("store", self.store), ("info", self.info),
                          ("view", self.view), ("content", self.content)):
            stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', src)
            self.assertEqual(stripped.count("{"), stripped.count("}"), name)
            self.assertEqual(stripped.count("("), stripped.count(")"), name)


if __name__ == "__main__":
    unittest.main()
