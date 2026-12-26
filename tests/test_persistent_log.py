"""Static contract tests for the persistent shell/guest log.

Device report 2026-12-26: after a PLAY crash there was no log file
in Files at all -- the launcher log lived only in @State/@Published
arrays. The shell must keep Documents/ps3native.log: shell lines
appended+flushed synchronously, guest stdout/stderr dup2'd onto the
same file at PLAY, 5 MB rotation keeping ps3native.log.old, Share
Log sharing the file, Clear Log truncating it. No swiftc here, so
pin the source contract; shell CI + device are compile/run proof.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
APP = ROOT / "templates" / "ios-app"
LOG = (APP / "PersistentLog.swift").read_text()
GUEST = (APP / "GuestLoader.swift").read_text()
CONTENT = (APP / "ContentView.swift").read_text()
CMAKE = (ROOT / "CMakeLists.txt").read_text()


class PersistentLogTests(unittest.TestCase):
    def test_log_file_in_documents_and_built(self):
        self.assertIn('"ps3native.log"', LOG)
        self.assertIn('"ps3native.log.old"', LOG)
        self.assertIn(".documentDirectory", LOG)
        self.assertIn("templates/ios-app/PersistentLog.swift", CMAKE)

    def test_shell_append_flushes(self):
        # O_APPEND: shell + guest writes land atomically at EOF and
        # cannot overwrite each other (no seek needed); direct
        # write loop (FileHandle.write can short-write silently)
        # + fsync per line.
        self.assertIn("O_WRONLY | O_CREAT | O_APPEND", LOG)
        self.assertIn("Darwin.write(fd,", LOG)
        self.assertIn("errno == EINTR", LOG)
        self.assertIn("fsync(fd)", LOG)

    def test_guest_streams_redirected_unbuffered(self):
        self.assertIn("dup2(fd, STDOUT_FILENO)", LOG)
        self.assertIn("dup2(fd, STDERR_FILENO)", LOG)
        self.assertIn("setvbuf(stdout, nil, _IONBF, 0)", LOG)
        self.assertIn("setvbuf(stderr, nil, _IONBF, 0)", LOG)
        # Redirect happens once, in play(), before the entry runs;
        # runEntry() delegates to play() so it inherits it.
        self.assertEqual(
            GUEST.count("PersistentLog.shared.redirectStandardStreams()"), 1)
        self.assertRegex(GUEST, r"func runEntry\(\) \{[^}]*play\(\)")
        self.assertLess(
            GUEST.index("PersistentLog.shared.redirectStandardStreams()"),
            GUEST.index("let code = fn()"))

    def test_rotation_cap_keeps_old(self):
        self.assertIn("5 * 1024 * 1024", LOG)
        self.assertIn("moveItem(at: logURL, to: oldLogURL)", LOG)
        self.assertIn("rotateIfNeededLocked()", LOG)

    def test_clear_truncates(self):
        self.assertIn("ftruncate(fd, 0)", LOG)
        self.assertIn("PersistentLog.shared.clear()", CONTENT)

    def test_share_log_shares_file(self):
        self.assertIn("ShareLink(item: PersistentLog.shared.logURL)",
                      CONTENT)
        self.assertNotIn('ShareLink(item: logLines.joined', CONTENT)

    def test_all_shell_lines_persist(self):
        self.assertIn("PersistentLog.shared.append(line)", GUEST)
        self.assertIn("PersistentLog.shared.append(line)", CONTENT)
        # The nxnative launcher has no on-screen log panel, so shell
        # lines go straight to the file (appendLog helper) and guest
        # lines are never mirrored/duplicated by the UI.
        self.assertNotIn("appendLog(line, persist: false)", CONTENT)
        # Session header + launch line: file exists before PLAY.
        self.assertIn("PersistentLog.shared.startSession()", CONTENT)

    def test_no_nslog_escapes_the_file(self):
        for swift in APP.glob("*.swift"):
            self.assertNotIn("NSLog(", swift.read_text(), swift.name)


if __name__ == "__main__":
    unittest.main()
