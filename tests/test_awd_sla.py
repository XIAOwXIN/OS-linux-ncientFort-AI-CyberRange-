"""SLA Check 机：按轮检测各队服务存活，连续失败达阈值扣分、达淘汰阈值出局。"""

import tempfile
import unittest
from pathlib import Path

from engine import awd


class TestAwdSla(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = awd.AwdStore(Path(self.tmp.name) / "awd_state.json")
        self.store.start(["t001", "t002"], [{"flag": "flag01", "zone": 1, "score": 100}])

    def tearDown(self):
        self.tmp.cleanup()

    def test_passing_tick_awards_tick_score(self):
        out = self.store.sla_check({"t001": True, "t002": True})
        self.assertTrue(out["ok"])
        self.assertEqual(self.store.data["scores"]["t001"], 10)
        self.assertEqual(out["teams"]["t001"]["streak"], 0)

    def test_two_consecutive_failures_apply_penalty(self):
        self.store.sla_check({"t001": False, "t002": True})
        self.assertEqual(self.store.data["scores"]["t001"], 0, "首次失败不扣分")
        self.store.sla_check({"t001": False, "t002": True})
        self.assertEqual(self.store.data["scores"]["t001"], -20, "第二次失败扣 sla_penalty")
        self.assertEqual(self.store.data["sla"]["t001"]["streak"], 2)

    def test_recovery_resets_streak(self):
        self.store.sla_check({"t001": False, "t002": True})
        self.store.sla_check({"t001": True, "t002": True})
        self.assertEqual(self.store.data["sla"]["t001"]["streak"], 0)
        self.assertEqual(self.store.data["scores"]["t001"], 10)

    def test_three_consecutive_failures_eliminate_team(self):
        for _ in range(3):
            out = self.store.sla_check({"t001": False, "t002": True})
        self.assertTrue(out["teams"]["t001"]["eliminated"])
        self.assertTrue(self.store.data["sla"]["t001"]["eliminated"])
        before = self.store.data["scores"]["t001"]
        self.store.sla_check({"t001": True, "t002": True})
        self.assertEqual(self.store.data["scores"]["t001"], before,
                         "出局队伍不再获得存活加分")

    def test_sla_state_survives_reload(self):
        self.store.sla_check({"t001": False, "t002": True})
        reloaded = awd.AwdStore(self.store.path)
        self.assertEqual(reloaded.data["sla"]["t001"]["streak"], 1)

    def test_unknown_team_is_ignored(self):
        out = self.store.sla_check({"t001": True, "ghost": False})
        self.assertNotIn("ghost", out["teams"])
        self.assertNotIn("ghost", self.store.data["sla"])


if __name__ == "__main__":
    unittest.main()
