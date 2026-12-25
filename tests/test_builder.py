import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "builder" / "ps3native_builder.py"


class BuilderTests(unittest.TestCase):
    def test_plan_prepares_ipa_and_data_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "game"
            executable = game_dir / "PS3_GAME" / "USRDIR" / "EBOOT.BIN"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"synthetic-eboot")
            digest = hashlib.sha256(b"synthetic-eboot").hexdigest()

            profile = {
                "schemaVersion": 1,
                "titleId": "TEST00000",
                "region": "TEST",
                "appVersion": "1.00",
                "format": "disc",
                "executables": [
                    {"path": "PS3_GAME/USRDIR/EBOOT.BIN", "sha256": digest}
                ],
                "engine": {"abi": 1, "ps3recompCommit": "e85647a"},
                "status": "research",
            }
            profile_path = tmp_path / "profile.json"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            out = tmp_path / "output"

            result = subprocess.run(
                [
                    sys.executable,
                    str(BUILDER),
                    "plan",
                    "--profile",
                    str(profile_path),
                    "--game-dir",
                    str(game_dir),
                    "--out",
                    str(out),
                ],
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            title_out = out / "TEST00000"
            self.assertTrue((title_out / "data" / "dev_hdd0").is_dir())
            self.assertTrue((title_out / "data" / "savedata").is_dir())
            manifest = json.loads((title_out / "build-manifest.json").read_text())
            self.assertTrue(manifest["readyToCompile"])
            self.assertEqual(manifest["outputs"]["ipa"], "TEST00000-PS3Native.ipa")
            self.assertIn("data folder", (title_out / "INSTALL.txt").read_text())


if __name__ == "__main__":
    unittest.main()
