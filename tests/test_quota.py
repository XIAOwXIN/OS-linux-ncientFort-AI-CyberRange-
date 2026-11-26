"""统一配额账本验收：对应 A3 契约 Q01-Q08 / TQ01-TQ06（同步账本部分）。

覆盖：
- TQ01 三角色全部可用：基础 2/2/2、池 4、总额 10
- TQ02 仅斥候解锁：基础 2/0/0、池 8；他队锁定数不影响本队
- TQ03 时辰中解锁：不补发基础、池余额不变
- TQ04 Bot 路径与真实 Agent 路径分配与扣减一致
- TQ05 并发竞争最后 0.5 点：原子扣减，最多一笔成功，不负
- TQ06 基础先扣、池后扣，池不足整笔拒绝（不半笔执行）
- 守恒：不超发、不负余额、不跨时辰累积（_reset_quota 每时辰重置）
"""
from __future__ import annotations

import threading
import unittest

from engine import config, rules
from engine.actions import COST, _spend_quota
from engine.engine import _negotiate, _reset_quota
from engine.state import build_state


class NullStore:
    def emit(self, *a, **k):
        return None


def _state(seed: int = 7, teams: int = 4):
    return build_state(config.load(), seed, teams, NullStore())


def _own(st, team, star: int):
    """直接给某队一个指定星级据点，用于推进阶段解锁。"""
    p = next(p for p in st.points.values() if p.owner is None and p.star == star)
    p.owner = team.id
    team.ever_owned = True
    return p


def _team_total(team) -> float:
    return round(sum(a.quota for a in team.agents.values()) + team.pool, 4)


class TestQuotaLedger(unittest.TestCase):
    # ---------------- TQ01 ----------------
    def test_tq01_all_unlocked_base_pool_total_10(self):
        st = _state(teams=2)
        team = st.teams["t001"]
        _own(st, team, 2)  # stage 1 → 三角色全部解锁
        _reset_quota(st)
        self.assertEqual(team.agents["scout"].quota, 2.0)
        self.assertEqual(team.agents["builder"].quota, 2.0)
        self.assertEqual(team.agents["striker"].quota, 2.0)
        self.assertEqual(team.pool, 4.0)
        self.assertEqual(_team_total(team), 10.0)

    # ---------------- TQ02 ----------------
    def test_tq02_only_scout_unlocked_pool_8_no_cross_team(self):
        st = _state(teams=4)  # 开局 stage 0 → 仅斥候解锁，每队 2 人锁定
        _reset_quota(st)
        for tid in ("t001", "t002", "t003", "t004"):
            team = st.teams[tid]
            self.assertEqual(team.agents["scout"].quota, 2.0, tid)
            self.assertEqual(team.agents["builder"].quota, 0.0, tid)
            self.assertEqual(team.agents["striker"].quota, 0.0, tid)
            # 4 + 2 锁定 * 2 = 8；若把全场锁定串入本队会变成 4 + 2*8 = 20
            self.assertEqual(team.pool, 8.0, tid)
            self.assertEqual(_team_total(team), 10.0, tid)

    # ---------------- TQ03 ----------------
    def test_tq03_midtick_unlock_no_backfill_pool_unchanged(self):
        st = _state(teams=2)
        team = st.teams["t001"]
        _reset_quota(st)  # stage 0
        self.assertEqual(team.agents["builder"].quota, 0.0)
        self.assertEqual(team.pool, 8.0)
        # 时辰中解锁司工/锐士（占领 2★），不调用 _reset_quota
        _own(st, team, 2)
        self.assertTrue(rules.role_unlocked(st.cfg, team, st.points, "builder"))
        self.assertTrue(rules.role_unlocked(st.cfg, team, st.points, "striker"))
        # 不补发基础 2，池余额不变
        self.assertEqual(team.agents["builder"].quota, 0.0)
        self.assertEqual(team.agents["striker"].quota, 0.0)
        self.assertEqual(team.pool, 8.0)

    # ---------------- TQ04 ----------------
    def test_tq04_bot_and_agent_paths_allocate_identically(self):
        cfg = config.load()

        def fresh():
            s = build_state(cfg, 7, 4, NullStore())
            _own(s, s.teams["t001"], 2)  # t001 stage 1，其余队 stage 0
            return s

        # Bot 路径：_reset_quota + _negotiate；Agent 路径：仅 _reset_quota
        st_bot = fresh()
        _reset_quota(st_bot)
        _negotiate(st_bot)
        st_agt = fresh()
        _reset_quota(st_agt)
        for tid in st_bot.teams:
            tb, ta = st_bot.teams[tid], st_agt.teams[tid]
            self.assertEqual(tb.pool, ta.pool, tid)
            for role in tb.agents:
                self.assertEqual(tb.agents[role].quota, ta.agents[role].quota,
                                 (tid, role))
                self.assertEqual(tb.agents[role].used, ta.agents[role].used,
                                 (tid, role))

    def test_tq04_same_spend_sequence_matches_across_paths(self):
        cfg = config.load()

        def fresh():
            s = build_state(cfg, 7, 2, NullStore())
            _own(s, s.teams["t001"], 2)
            _reset_quota(s)
            return s

        st_bot, st_agt = fresh(), fresh()
        tb, ta = st_bot.teams["t001"], st_agt.teams["t001"]
        # 相同扣减序列：锐士 breach(2) 耗尽基础，再 breach(2) 抽池
        for _ in range(2):
            r_b = _spend_quota(tb, tb.agents["striker"], "breach")
            r_a = _spend_quota(ta, ta.agents["striker"], "breach")
            self.assertEqual(r_b, r_a)
        self.assertEqual(tb.agents["striker"].used, ta.agents["striker"].used)
        self.assertEqual(tb.pool, ta.pool)
        self.assertEqual(tb.pool, 2.0)  # 4 - 2 = 2

    # ---------------- TQ05 ----------------
    def test_tq05_concurrent_race_last_half_point_atomic(self):
        st = _state(teams=2)
        team = st.teams["t001"]
        _own(st, team, 2)
        _reset_quota(st)
        agent = team.agents["scout"]
        agent.quota = 0.0
        agent.used = 0.0
        team.pool = 0.5  # 只剩最后半点（probe 成本 0.5）
        results: list[bool] = []
        barrier = threading.Barrier(2)

        def worker():
            barrier.wait()
            results.append(_spend_quota(team, agent, "probe"))

        ts = [threading.Thread(target=worker) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(sum(results), 1)  # 最多一笔成功
        self.assertEqual(team.pool, 0.0)   # 不负、不超发
        self.assertGreaterEqual(team.pool, 0.0)

    # ---------------- TQ06 ----------------
    def test_tq06_base_first_then_pool_whole_reject(self):
        st = _state(teams=2)
        team = st.teams["t001"]
        _own(st, team, 2)
        _reset_quota(st)
        COST["_tq06_stage"] = 3.0  # 模拟一个 3 点阶段（COST 中无 3 成本技能）
        try:
            striker = team.agents["striker"]
            # 池充足：基础 2 + 池 1 = 3 → 成功
            team.pool = 1.0
            striker.quota = 2.0
            striker.used = 0.0
            self.assertTrue(_spend_quota(team, striker, "_tq06_stage"))
            self.assertEqual(striker.used, 3.0)
            self.assertEqual(team.pool, 0.0)     # 池扣 1
            # 池不足：基础 2 不够 3，池 0 → 整笔拒绝，不扣基础、不扣池
            team.pool = 0.0
            striker.quota = 2.0
            striker.used = 0.0
            self.assertFalse(_spend_quota(team, striker, "_tq06_stage"))
            self.assertEqual(striker.used, 0.0)
            self.assertEqual(team.pool, 0.0)
        finally:
            del COST["_tq06_stage"]

    # ---------------- 守恒 / 不超发 / 不跨时辰 ----------------
    def test_conservation_no_overspend_and_pool_exhaustion(self):
        st = _state(teams=2)
        team = st.teams["t001"]
        _own(st, team, 2)
        _reset_quota(st)  # 2/2/2 + 池 4 = 10
        scout = team.agents["scout"]
        spent = 0
        for _ in range(50):
            if _spend_quota(team, scout, "recon_area"):
                spent += 1
            else:
                break
        # 基础 2 + 池 4 = 6 次 1 成本，之后拒绝
        self.assertEqual(spent, 6)
        self.assertEqual(team.pool, 0.0)
        self.assertGreaterEqual(team.pool, 0.0)
        self.assertEqual(scout.used, 6.0)

    def test_reset_does_not_carry_over(self):
        st = _state(teams=2)
        team = st.teams["t001"]
        _own(st, team, 2)
        _reset_quota(st)
        _spend_quota(team, team.agents["scout"], "recon_area")  # 用掉 1
        self.assertEqual(team.agents["scout"].used, 1.0)
        # 下个时辰重置：used 归零、池回满、不累积
        _reset_quota(st)
        self.assertEqual(team.agents["scout"].used, 0.0)
        self.assertEqual(team.pool, 4.0)
        self.assertEqual(_team_total(team), 10.0)


if __name__ == "__main__":
    unittest.main()
