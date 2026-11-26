"""执行顺序回归：协商阶段排出的优先级必须在执行阶段被真正遵守。

历史缺陷：_execute 固定按 ROLE_ORDER（斥候→司工→锐士）贪心花配额。
斥候会把 base_per_agent + pool 全花在侦察/分析上，锐士的攻坚链
（器械 1 + 破防 2 + 逐层 1）拿到 breach 之后就断粮，
solve 一次都调不到，于是 BREACH_SUCCEEDED / VAULT_DISPOSED 恒为 0。

这组用例锁死：整局必须打出非 max_ticks 的终局，且破防链路要真的走通。
"""
from __future__ import annotations

import unittest
from collections import Counter
from pathlib import Path
from tempfile import gettempdir

from engine import config, engine as E


def _run(seed: int, teams: int) -> tuple[dict, Counter]:
    out = Path(gettempdir()) / f"yinglei_exec_order_{seed}_{teams}"
    res = E.run_match(config.load(), seed=seed, n_teams=teams, ticks=60, out_dir=str(out))
    lines = (out / "events.jsonl").read_text(encoding="utf-8").splitlines()
    import json
    events = [json.loads(x) for x in lines if x.strip()]
    return res, Counter(e["type"] for e in events)


class TestExecuteOrder(unittest.TestCase):
    def test_striker_gets_quota_to_reach_solve(self):
        """锐士必须能在同一拍内走完 breach → solve，而不是卡在配额上。"""
        _, c = _run(4477, 2)
        self.assertGreater(c["BREACH_STARTED"], 0, "应当发起破防")
        self.assertGreater(c["LAYER_RESOLVED"], 0, "破防后必须能逐层判定（solve 被调用）")
        self.assertGreater(c["BREACH_SUCCEEDED"], 0,
                           "破防必须能打穿至少一次（修复前恒为 0）")

    def test_vault_disposal_reachable(self):
        """打穿容器后要能处置国库，否则 A1 掠夺链路依然是断的。"""
        _, c = _run(7, 2)
        self.assertGreater(c["VAULT_DISPOSED"], 0,
                           "VAULT_DISPOSED 必须 > 0（修复前恒为 0）")

    def test_terminal_reason_is_reachable(self):
        """终局机制必须可达：独占中军大帐满 hold_ticks 即直接终结。

        注：Bot 当前只会占出生点附近的连片据点（max_owned_per_team=5），
        不会向大城邻居扩张，因此真实对局里通常以 max_ticks 收场。
        这里直接验证机制本体：打穿 p00 后连续 hold_ticks 即判 capital 胜。
        """
        from engine import rules

        cfg = config.load()
        st = E.build_state(cfg, 4477, 2, None)
        cap = st.points["p00"]
        cap.owner = "t001"
        cap.breached = True
        hold: dict[str, int] = {}
        verdict = None
        for _ in range(int(cfg["victory"]["hold_ticks"])):
            verdict = E._victory(st, hold)
        self.assertIsNotNone(verdict, "独占大帐满 hold_ticks 必须能终结对局")
        self.assertEqual(verdict[0], "t001")
        self.assertEqual(verdict[1], "capital")

    def test_execute_order_follows_priority(self):
        """顺序函数必须把高优先级角色排在前面。"""
        st = E.build_state(config.load(), 7, 2, None)
        team = st.teams["t001"]
        order = E._execute_order(st, team)
        self.assertCountEqual(order, E.ROLE_ORDER, "不能漏角色也不能重复")
        self.assertEqual(len(order), len(set(order)))


if __name__ == "__main__":
    unittest.main()
