"""赛季榜：Elo 系数、两两结算、扣分口径、每日预算与名次规则。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from engine import config, season
from engine.engine import run_match
from engine.state import build_state


class CaptureStore:
    def __init__(self):
        self.events = []

    def emit(self, tick, phase, type, payload, **kwargs):
        self.events.append({"tick": tick, "phase": phase, "type": type,
                            "payload": payload, **kwargs})


class TestSeasonMath(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def test_elo_factor_clamped(self):
        self.assertEqual(season.factor(self.cfg, 1500), 1.0)
        self.assertAlmostEqual(season.factor(self.cfg, 1100), 0.85)
        self.assertAlmostEqual(season.factor(self.cfg, 1900), 1.15)
        self.assertAlmostEqual(season.factor(self.cfg, 900), 0.85)
        self.assertAlmostEqual(season.factor(self.cfg, 2200), 1.15)
        self.assertGreater(season.factor(self.cfg, 1700), 1.0)

    def test_elo_two_teams(self):
        out = season.elo_update({"t001": 1500.0, "t002": 1500.0},
                                {"t001": 100.0, "t002": 80.0}, 32.0)
        self.assertAlmostEqual(out["t001"], 1516.0)
        self.assertAlmostEqual(out["t002"], 1484.0)

    def test_elo_tie_and_order_independent(self):
        scores = {"t001": 90.0, "t002": 90.0, "t003": 50.0}
        a = season.elo_update({"t001": 1500, "t002": 1500, "t003": 1500}, scores, 32)
        b = season.elo_update({"t003": 1500, "t001": 1500, "t002": 1500}, scores, 32)
        self.assertEqual(a, b)
        self.assertAlmostEqual(a["t001"], a["t002"])
        self.assertGreater(a["t001"], a["t003"])

    def test_single_team_no_pair(self):
        out = season.elo_update({}, {"t001": 10.0}, 32.0)
        self.assertEqual(out, {"t001": 1500.0})

    def test_tier_by_threshold(self):
        self.assertEqual(season.tier(self.cfg, 0), "列兵")
        self.assertEqual(season.tier(self.cfg, 499), "都尉")
        self.assertEqual(season.tier(self.cfg, 100000), "元帅")


class TestSeasonLedger(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.tmp = tempfile.TemporaryDirectory()
        self.runs = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, name="r1", scores=None, events=None, cfg=None, started="2026-01-01T00:00:00"):
        cfg = cfg or self.cfg
        scores = scores or {"t001": 100.0, "t002": 80.0}
        d = self.runs / name
        d.mkdir(parents=True, exist_ok=True)
        ranking = [{"team_id": tid, "name": f"队伍{tid[-1]}", "score": score}
                   for tid, score in scores.items()]
        (d / "result.json").write_text(json.dumps({
            "seed": 1, "teams": len(scores), "ticks": 10, "reason": "max_ticks",
            "champion": next(iter(scores)), "config_hash": cfg["_hash"],
            "ranking": ranking,
        }, ensure_ascii=False), encoding="utf-8")
        (d / "meta.json").write_text(json.dumps({"seed": 1, "started_at": started}),
                                     encoding="utf-8")
        lines = [json.dumps(ev, ensure_ascii=False) for ev in (events or [])]
        (d / "events.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""),
                                        encoding="utf-8")
        return d

    def test_deductions_from_events(self):
        events = [
            {"tick": 1, "type": "RECON_SCAN", "team_id": "t001", "payload": {"fake": True}},
            {"tick": 1, "type": "RECON_SCAN", "team_id": "t001", "payload": {"fake": False}},
            {"tick": 2, "type": "COUNTER_RECON", "team_id": "t001", "payload": {"target": "t002"}},
            {"tick": 2, "type": "AUTH_DENIED", "team_id": "t001", "payload": {}},
            {"tick": 3, "type": "PRECOND_FAILED", "team_id": "t002", "payload": {"code": "429_COOLDOWN"}},
            {"tick": 3, "type": "CONFLICT", "team_id": "t001", "payload": {"target": None}},
        ]
        d = self._run(events=events)
        snap = season.snapshot(d, self.cfg)
        # t001：蜜罐 6 + 越权 10；t002：被反侦察 10；冷却与空目标不计
        self.assertAlmostEqual(snap["deductions"]["t001"], 16.0)
        self.assertAlmostEqual(snap["deductions"]["t002"], 10.0)
        self.assertEqual(snap["detail"]["t001"], {"honeypot": 1, "invalid": 1})

    def test_multi_account_counts_net_and_caps(self):
        events = [{"tick": 1, "type": "CONFLICT", "team_id": "t001",
                   "payload": {"target": "p00"}}]
        d = self._run(scores={"t001": 100000.0, "t002": 10.0}, events=events)
        snap = season.snapshot(d, self.cfg)
        self.assertAlmostEqual(snap["deductions"]["t001"], 500.0)
        # 普通据点撞车属于正常协同失败，不计扣分
        normal = [{"tick": 1, "type": "CONFLICT", "team_id": "t001",
                   "payload": {"target": "p03"}}]
        d = self._run(name="normal", events=normal)
        self.assertAlmostEqual(season.snapshot(d, self.cfg)["deductions"]["t001"], 0.0)

    def test_daily_limit_per_type(self):
        events = [{"tick": 1, "type": "AUTH_DENIED", "team_id": "t001", "payload": {}}
                  for _ in range(40)]
        d = self._run(events=events)
        snap = season.snapshot(d, self.cfg)
        self.assertAlmostEqual(snap["deductions"]["t001"], 30 * 10.0)
        # 换到第二个赛程日可再计 30 次
        events += [{"tick": 11, "type": "AUTH_DENIED", "team_id": "t001", "payload": {}}
                   for _ in range(40)]
        d = self._run(name="r2", events=events)
        snap = season.snapshot(d, self.cfg)
        self.assertAlmostEqual(snap["deductions"]["t001"], 60 * 10.0)

    def test_league_elo_and_rank_score(self):
        self._run()
        board = season.league(self.runs, self.cfg)
        rows = board["rows"]
        self.assertEqual([r["teamId"] for r in rows], ["t001", "t002"])
        self.assertEqual(rows[0]["rank"], 1)
        match = board["runs"][0]["rows"]
        self.assertAlmostEqual(match[0]["rankScore"], 100.0)
        self.assertAlmostEqual(match[0]["eloAfter"], 1516.0)
        self.assertAlmostEqual(match[1]["eloAfter"], 1484.0)
        self.assertEqual(board["season"]["excluded"], 0)

    def test_excludes_other_config_hash(self):
        self._run()
        old = json.loads(json.dumps(self.cfg))
        old["_hash"] = "deadbeefdeadbeef"
        self._run(name="old", cfg=old)
        board = season.league(self.runs, self.cfg)
        self.assertEqual(board["season"]["excluded"], 1)
        self.assertEqual(len(board["rows"]), 2)

    def test_last_five_average_and_ties(self):
        for i in range(6):
            self._run(name=f"m{i}", scores={"t001": 10.0 * (i + 1), "t002": 10.0 * (i + 1)},
                      started=f"2026-01-0{i + 1}T00:00:00")
        board = season.league(self.runs, self.cfg)
        a, b = board["rows"]
        # 6 场只取最近 5 场：20+30+40+50+60 = 200 → 均值 40；并列同分同名次
        self.assertAlmostEqual(a["seasonScore"], 40.0)
        self.assertEqual(a["matches"], 6)
        self.assertTrue(a["fullAttendance"])
        self.assertEqual(a["rank"], b["rank"])


class TestDailyBudget(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def test_award_caps_positive_score(self):
        cfg = json.loads(json.dumps(self.cfg))
        cfg["season"]["daily_budget"] = 10
        st = build_state(cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        st.tick = 1
        self.assertAlmostEqual(st.award(t1, 8), 8.0)
        self.assertAlmostEqual(st.award(t1, 5), 2.0)
        self.assertAlmostEqual(t1.score, 10.0)
        self.assertEqual([e["type"] for e in st.store.events], ["SCORE_CAPPED"])
        # 负分不占预算，且照扣
        self.assertAlmostEqual(st.award(t1, -4), -4.0)
        self.assertAlmostEqual(t1.score, 6.0)
        # 次日重置
        st.tick = 11
        self.assertAlmostEqual(st.award(t1, 7), 7.0)
        self.assertAlmostEqual(t1.score, 13.0)

    def test_award_uses_low_budget_config(self):
        cfg = json.loads(json.dumps(self.cfg))
        cfg["season"]["daily_budget"] = 10
        cfg["season"]["ticks_per_day"] = 2
        st = build_state(cfg, 7, 1, CaptureStore())
        t1 = st.teams["t001"]
        st.tick = 1
        st.award(t1, 6)
        st.award(t1, 6)
        self.assertAlmostEqual(t1.score, 10.0)
        self.assertAlmostEqual(st.daily_gain["t001"], 10.0)
        st.tick = 3
        st.award(t1, 6)
        self.assertAlmostEqual(t1.score, 16.0)

    def test_match_respects_budget(self):
        cfg = json.loads(json.dumps(self.cfg))
        cfg["season"]["daily_budget"] = 60
        with tempfile.TemporaryDirectory() as tmp:
            run_match(cfg, seed=3, n_teams=4, ticks=20, out_dir=tmp)
            events = [json.loads(line) for line in
                      (Path(tmp) / "events.jsonl").read_text(encoding="utf-8").splitlines()
                      if line.strip()]
        capped = [e for e in events if e["type"] == "SCORE_CAPPED"]
        self.assertTrue(capped)
        daily = [e for e in events if e["type"] == "RESOURCE_TICK"]
        self.assertTrue(all(e["payload"]["dailyGain"] <= 60 + 1e-6 for e in daily))

    def test_config_requires_season_budget(self):
        bad = json.loads(json.dumps(self.cfg))
        del bad["season"]["daily_budget"]
        with self.assertRaises(ValueError):
            config.validate(bad)


if __name__ == "__main__":
    unittest.main()
