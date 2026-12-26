"""MultiStream mailbox FIFO + RCHCNT park pipeline patches."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "builder"))
import pipeline  # noqa: E402

LV2 = """
#include "ps3emu/log_first.h"
        if (code == 128) spu_channel_write(&spu->ch_in_mbox, result);
        if (code < 64) spu_channel_write(&spu->ch_in_mbox, result);
        if (spu_channel_has_data(&c->ch_in_mbox)) {
            spu_ch_wake(c);
            int waited = 0;
            while (spu_channel_has_data(&c->ch_in_mbox) && waited < 250) {
                waited++;
            }
        }
        spu_channel_write(&c->ch_in_mbox, val);
        spu_ch_wake(c);
        ctx->gpr[3] = 0;
"""

CH = """
        return (uint32_t)ctx->rcv_evt_n + ctx->ch_in_mbox.count;           /* readable */
"""


class MultistreamPatchTests(unittest.TestCase):
    def test_mailbox_fifo_depth4(self):
        out = pipeline.patched_lv2_register_text(LV2, Path("/tmp"))
        self.assertIn("SPU_IN_MBOX_HW_DEPTH", out)
        self.assertIn("ps3native_spu_channel_try_write", out)
        self.assertIn("ps3native_spu_channel_push_front", out)
        self.assertNotIn("spu_channel_write(&c->ch_in_mbox, val)", out)
        self.assertNotIn("spu_channel_write(&spu->ch_in_mbox, result)", out)
        self.assertIn("write_spu_mb", out)  # mailbox log restored
        self.assertIn("CELL_EBUSY", out)

    def test_mailbox_anchor_missing_blocks(self):
        with self.assertRaises(pipeline.PipelineBlocked):
            pipeline.patched_lv2_register_text("int x;", Path("/tmp"))

    def test_rchcnt_park(self):
        out = pipeline.patched_spu_channels_text(CH, Path("/tmp"))
        self.assertIn("park MultiStream", out)
        self.assertIn("0x1764u", out)
        self.assertIn("nanosleep", out)

    def test_rchcnt_anchor_missing_blocks(self):
        with self.assertRaises(pipeline.PipelineBlocked):
            pipeline.patched_spu_channels_text("int x;", Path("/tmp"))


if __name__ == "__main__":
    unittest.main()
