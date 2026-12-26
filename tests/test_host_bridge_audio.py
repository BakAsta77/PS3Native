"""Static contract tests for HostBridge audio (device crash regression).

Device crash 2026-12-26: AVAudioSourceNode connected with an
interleaved float32 format threw NSOSStatusErrorDomain -10868 in
setFormat during PLAY (ObjC exception, uncatchable in Swift).
AVAudioEngine requires non-interleaved standard formats; the main
mixer resamples to hardware rate/channels. No swiftc here, so pin
the source contract; shell CI + device are the compile/run proof.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
BRIDGE = (ROOT / "templates" / "ios-app" / "HostBridge.swift").read_text()


class HostBridgeAudioTests(unittest.TestCase):
    def test_no_interleaved_engine_format(self):
        self.assertNotIn("interleaved: true", BRIDGE)
        self.assertIn("standardFormatWithSampleRate: 48_000, channels: 2",
                      BRIDGE)
        self.assertIn("!format.isInterleaved", BRIDGE)

    def test_session_and_hardware_validation(self):
        self.assertIn("setCategory(.playback", BRIDGE)
        self.assertIn("setPreferredSampleRate(48_000)", BRIDGE)
        self.assertIn("outputFormat(forBus: 0)", BRIDGE)
        self.assertIn("hw.sampleRate > 0", BRIDGE)

    def test_render_block_non_interleaved_channels(self):
        self.assertIn("abl.count >= 2", BRIDGE)
        # Deinterleave via locals so untrusted guest samples are
        # sanitised (finite + clamped) before reaching the mixer.
        self.assertIn("let l = ring[at * 2], r = ring[at * 2 + 1]",
                      BRIDGE)
        self.assertIn("outL[i] = l.isFinite ? max(-1, min(1, l)) : 0",
                      BRIDGE)
        self.assertIn("outR[i] = r.isFinite ? max(-1, min(1, r)) : 0",
                      BRIDGE)

    def test_failure_is_silent_not_fatal(self):
        # audioReady cleared up front and on catch; failure logs.
        self.assertGreaterEqual(BRIDGE.count("store(Off.audioReady, 0)"), 2)
        self.assertIn("guest will run silent", BRIDGE)


if __name__ == "__main__":
    unittest.main()
