"""A3 Q09：身份、参数、资源和动作前置失败不得扣配额。"""
from __future__ import annotations

import unittest

from engine import config
from engine.actions import perform
from engine.engine import _reset_quota
from engine.state import build_state


class NullStore:
    def emit(self, *args, **kwargs):
        return None


class TestQ09Preconditions(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.st = build_state(self.cfg, 7, 1, NullStore())
        self.team = self.st.teams["t001"]
        _reset_quota(self.st)
        self.agent = self.team.agents["scout"]
        self.point = next(p for p in self.st.points.values() if p.star == 1)

    def _quota_snapshot(self):
        return self.agent.used, self.agent.remaining, self.team.pool

    def test_resource_failure_does_not_consume_quota(self):
        self.point.cover[self.team.id] = float(self.cfg["analysis"]["coverage_cap"])
        self.team.resources["stone"] = 0
        self.team.resources["food"] = 0
        before = self._quota_snapshot()

        result = perform(self.st, self.team, self.agent, "build_outpost",
                         {"pointId": self.point.id})

        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "PRECOND_RESOURCE")
        self.assertEqual(self._quota_snapshot(), before)

    def test_target_precondition_failure_does_not_consume_quota(self):
        self.point.owner = "t001"
        before = self._quota_snapshot()

        result = perform(self.st, self.team, self.agent, "build_outpost",
                         {"pointId": self.point.id})

        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "409_OWNED")
        self.assertEqual(self._quota_snapshot(), before)

    def test_missing_required_parameter_is_rejected_before_quota(self):
        before = self._quota_snapshot()

        result = perform(self.st, self.team, self.agent, "build_outpost", {})

        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "400_PARAMS")
        self.assertEqual(self._quota_snapshot(), before)

    def test_skill_precondition_failure_after_previous_success_does_not_charge_again(self):
        first = perform(self.st, self.team, self.agent, "recon_area", {})
        self.assertTrue(first["ok"])
        used_after_first = self.agent.used
        pool_after_first = self.team.pool

        second = perform(self.st, self.team, self.agent, "recon_area", {})

        self.assertFalse(second["ok"])
        self.assertEqual(second["code"], "410_PRECOND")
        self.assertEqual(self.agent.used, used_after_first)
        self.assertEqual(self.team.pool, pool_after_first)


if __name__ == "__main__":
    unittest.main()
