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
