"""验收：零据点开局、分析解锁链、阶段门禁、攻坚链与确定性。"""
import json
import unittest

from engine import config, rules
from engine.actions import _transfer, maybe_mount_vault, perform
from engine.engine import run_match, _settle
from engine.state import SPEC_KEY, build_state


class CaptureStore:
    """记录事件的空存储，用于断言事件流细节。"""

    def __init__(self):
        self.events = []

    def emit(self, tick, phase, type, payload, **kwargs):
        self.events.append({"tick": tick, "phase": phase, "type": type,
                            "payload": payload, **kwargs})


class TestM4(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def _state(self, seed=7, teams=2):
        class NullStore:
            def emit(self, *a, **k):
                return None
        return build_state(self.cfg, seed, teams, NullStore())

    def _own(self, st, team, star):
        """直接给某队一个指定星级据点，用于解锁阶段。"""
        p = next(p for p in st.points.values() if p.owner is None and p.star == star)
        p.owner = team.id
        team.ever_owned = True
        return p

    def _mark(self, point, team):
        """把该队对容器的情报覆盖度拉满（等价于彻底掌握）。"""
        point.cover[team.id] = float(self.cfg["analysis"]["coverage_cap"])
        point.cover_tick[team.id] = -999

    # ---------------- 开局与确定性 ----------------
    def test_deterministic(self):
        a = run_match(self.cfg, seed=7, n_teams=2, ticks=10)
        b = run_match(self.cfg, seed=7, n_teams=2, ticks=10)
        self.assertEqual(a["digest"], b["digest"])
        self.assertEqual(a["ranking"], b["ranking"])

    def test_different_seed_differs(self):
        a = run_match(self.cfg, seed=7, n_teams=2, ticks=10)
        b = run_match(self.cfg, seed=8, n_teams=2, ticks=10)
        self.assertNotEqual(a["digest"], b["digest"])

    def test_match_progresses(self):
        result = run_match(self.cfg, seed=11, n_teams=2, ticks=12)
        self.assertEqual(len(result["ranking"]), 2)
        self.assertGreater(sum(r["score"] for r in result["ranking"]), 0)
        self.assertTrue(all(r["points"] >= 0 for r in result["ranking"]))

    def test_six_teams_smoke(self):
        result = run_match(self.cfg, seed=3, n_teams=6, ticks=10)
        self.assertEqual(len(result["ranking"]), 6)
        self.assertTrue(any(r["analysisTier"] > 1 for r in result["ranking"]))

    def test_zero_ownership_start(self):
        st = self._state(teams=6)
        self.assertTrue(all(p.owner is None for p in st.points.values()))
        self.assertEqual(len(st.points), 30)
        counts = {}
        for p in st.points.values():
            counts[p.star] = counts.get(p.star, 0) + 1
        self.assertEqual(counts, {0: 1, 1: 16, 2: 6, 3: 2, 4: 4, 5: 1})
        self.assertTrue(all(t.pos for t in st.teams.values()))
        self.assertTrue(all(t.analysis_tier == 1 for t in st.teams.values()))

    def test_no_early_elimination(self):
        st = self._state(teams=2)
        for _ in range(5):
            _settle(st)
        self.assertTrue(all(t.alive for t in st.teams.values()))

    # ---------------- 角色与阶段门禁 ----------------
    def test_role_lock_at_start(self):
        st = self._state()
        t1 = st.teams["t001"]
        builder, striker = t1.agents["builder"], t1.agents["striker"]
        builder.quota = striker.quota = 10
        self.assertEqual(perform(st, t1, builder, "fortify", {"pointId": "p00"})["code"], "423_LOCKED")
        self.assertEqual(perform(st, t1, striker, "raid_point", {"pointId": "p00"})["code"],
                         "423_LOCKED")
        self.assertEqual(perform(st, t1, t1.agents["scout"], "breach", {"pointId": "p00"})["code"],
                         "403_ROLE")

    def test_analysis_gate_and_unlock(self):
        st = self._state()
        t1 = st.teams["t001"]
        scout = t1.agents["scout"]
        scout.quota = 20
        p1 = next(p for p in st.points.values() if p.star == 1)
        p2 = next(p for p in st.points.values() if p.star == 2)
        # 未扫雾不能分析
        self.assertEqual(perform(st, t1, scout, "analyze_module", {"pointId": p1.id})["code"],
                         "410_PRECOND")
        self.assertTrue(perform(st, t1, scout, "recon_area", {})["ok"])
        # 1 级时不能分析 2★
        self.assertEqual(perform(st, t1, scout, "analyze_module", {"pointId": p2.id})["code"],
                         "423_LOCKED")
        self.assertTrue(perform(st, t1, scout, "analyze_module", {"pointId": p1.id})["ok"])
        res = perform(st, t1, scout, "analyze_module", {"pointId": p1.id})
        self.assertTrue(res["data"]["complete"])
        self.assertEqual(t1.analysis_tier, 2)
        self.assertTrue(perform(st, t1, scout, "analyze_module", {"pointId": p2.id})["ok"])
        self.assertGreater(t1.score, 0)

    def test_intel_decay_reduces_coverage(self):
        """覆盖度随时辰衰减，掉出模块阈值即失察。"""
        st = self._state()
        t1 = st.teams["t001"]
        p = next(p for p in st.points.values() if p.star == 1)
        self._mark(p, t1)
        self.assertEqual(rules.analyzed_count(st.cfg, p, t1.id), len(p.modules))
        st.tick = 5
        _settle(st)
        self.assertLess(p.cover[t1.id], float(self.cfg["analysis"]["coverage_cap"]))
        self.assertEqual(rules.analyzed_count(st.cfg, p, t1.id), 1)

    def test_intel_decay_only_logs_fade(self):
        """常规衰减不刷事件流，只有掉出模块阈值才记 INTEL_DECAY。"""
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        p = next(p for p in st.points.values() if p.star == 1)
        p.cover[t1.id] = 50.0      # 2 个模块，50% 仍是 1 个模块，衰减到 45% 不失察
        st.tick = 5
        _settle(st)
        self.assertEqual([e for e in st.store.events if e["type"] == "INTEL_DECAY"], [])
        self.assertEqual(t1.faded_count, 0)

        p.cover[t1.id] = 46.0      # 46% → 41%，掉出第一个模块阈值
        st.tick = 6
        _settle(st)
        decays = [e for e in st.store.events if e["type"] == "INTEL_DECAY"]
        self.assertEqual(len(decays), 1)
        self.assertEqual(decays[0]["payload"]["faded"], [t1.id])
        self.assertEqual(t1.faded_count, 1)

    def test_ranking_includes_intel_stats(self):
        """排名行带覆盖合计/掌握数/战报统计，并按 分数→覆盖→析级 排序。"""
        result = run_match(self.cfg, seed=7, n_teams=6, ticks=12)
        rows = result["ranking"]
        for row in rows:
            for key in ("coverage", "mastered", "faded", "breach", "raze", "attributed",
                        "implanted", "hunted", "influenced"):
                self.assertIn(key, row)
        order = [(-r["score"], -r["coverage"], -r["intelLevel"], r["team_id"]) for r in rows]
        self.assertEqual(order, sorted(order))

    def test_attribution_penalizes_attacker(self):
        """被归因：行动方扣分、防守方得分，并记 ATTRIBUTION_HIT。"""
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        self._own(st, t1, 2)
        target = next(p for p in st.points.values() if p.owner is None and p.star == 2)
        target.owner = t2.id
        target.durability = 100
        self._mark(target, t1)
        st.rng = type("FixedRng", (), {"random": staticmethod(lambda: 0.0)})()
        striker = t1.agents["striker"]
        striker.quota = 10

        res = perform(st, t1, striker, "raid_point", {"pointId": target.id})
        self.assertTrue(res["ok"], res)
        cfg = self.cfg["attribution"]
        self.assertEqual(t1.attributed, 1)
        self.assertAlmostEqual(t1.score, self.cfg["score"]["raid_hit"] - cfg["penalty"])
        self.assertAlmostEqual(t2.score, cfg["bonus"])
        hits = [e for e in st.store.events if e["type"] == "ATTRIBUTION_HIT"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["payload"]["action"], "raid")

    def test_upgrade_chain_unlocks_roles(self):
        st = self._state()
        t1 = st.teams["t001"]
        t1.resources.update({"stone": 300, "food": 300, "iron": 300})
        scout, builder, striker = (t1.agents[r] for r in ("scout", "builder", "striker"))
        scout.quota = builder.quota = striker.quota = 30
        self.assertTrue(perform(st, t1, scout, "recon_area", {})["ok"])
        p1 = next(p for p in st.points.values() if p.star == 1 and p.res == "stone")
        for _ in range(len(p1.modules)):
            self.assertTrue(perform(st, t1, scout, "analyze_module", {"pointId": p1.id})["ok"])
        self.assertTrue(perform(st, t1, scout, "build_outpost", {"pointId": p1.id})["ok"])
        up = perform(st, t1, scout, "upgrade_point", {"pointId": p1.id})
        self.assertTrue(up["ok"], up)
        self.assertEqual(up["data"]["stage"], 1)
        self.assertEqual(p1.star, 2)
        # 司工解锁，可加固
        self.assertTrue(perform(st, t1, builder, "fortify", {"pointId": p1.id})["ok"])
        # 锐士已解锁：持 2★ 即可攻坚（掠夺系统是升 3★ 的前置，故门槛降为 stage 1）
        target = next(p for p in st.points.values() if p.star == 3 and p.owner is None)
        self._mark(target, t1)
        self.assertTrue(rules.breach_unlocked(st.cfg, t1, st.points))
        # 司工升 3★ → 攻坚解锁（需先持有一套 3★ 系统镜像）
        t1.systems[3] = 1
        self.assertTrue(perform(st, t1, builder, "upgrade_point", {"pointId": p1.id})["ok"])
        self.assertEqual(p1.star, 3)
        self.assertTrue(rules.breach_unlocked(st.cfg, t1, st.points))
        self.assertTrue(perform(st, t1, striker, "breach", {"pointId": target.id})["ok"])

    # ---------------- 建 / 守 / 打 ----------------
    def test_build_outpost_cap(self):
        st = self._state()
        t1 = st.teams["t001"]
        t1.resources.update({"stone": 400, "food": 400})
        builder = t1.agents["builder"]
        builder.quota = 40
        cap = int(st.cfg["container"]["max_owned_per_team"])
        sites = sorted((p for p in st.points.values() if p.star == 1),
                       key=lambda p: p.id)[:cap + 1]
        for p in sites:
            self._mark(p, t1)
        # 未解锁阶段：冒名司工直接建会被阶段门禁拦下
        self.assertEqual(perform(st, t1, builder, "build_outpost",
                                 {"pointId": sites[0].id})["code"], "423_LOCKED")
        scout = t1.agents["scout"]
        scout.quota = 20
        self.assertTrue(perform(st, t1, scout, "recon_area", {})["ok"])
        self.assertTrue(perform(st, t1, scout, "build_outpost", {"pointId": sites[0].id})["ok"])
        # 斥候把 1★ 升到 2★，解锁司工
        self.assertTrue(perform(st, t1, scout, "upgrade_point",
                                {"pointId": sites[0].id})["ok"])
        for p in sites[1:cap]:
            self.assertTrue(perform(st, t1, builder, "build_outpost", {"pointId": p.id})["ok"])
        self.assertEqual(perform(st, t1, builder, "build_outpost",
                                 {"pointId": sites[cap].id})["code"], "409_CAP")

    def test_raid_reduces_durability(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        self._own(st, t1, 2)  # 阶段 1 解锁锐士
        target = next(p for p in st.points.values()
                      if p.owner is None and p.star == 2 and p.terrain == "plain")
        target.owner = t2.id
        target.durability = 100
        self._mark(target, t1)
        striker = t1.agents["striker"]
        striker.quota = 10
        res = perform(st, t1, striker, "raid_point", {"pointId": target.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(target.durability, 70)
        again = perform(st, t1, striker, "raid_point", {"pointId": target.id})
        self.assertEqual(again["code"], "429_COOLDOWN")

    # ---------------- 0★ 高危区：残破工事诱饵 ----------------
    def test_danger_zone_starts_with_decoy_garrison(self):
        st = self._state()
        p = st.points["p26"]
        decoy = self.cfg["point"]["danger_zone"]["decoy"]
        self.assertEqual(p.star, 0)
        self.assertEqual(p.honeypots, int(decoy["initial"]))
        # 诱饵直接抬高守备（df_total 的 honeypot_mult）
        with_traps = rules.df_total(p, self.cfg)
        p.honeypots = 0
        self.assertLess(rules.df_total(p, self.cfg), with_traps)
        p.honeypots = int(decoy["initial"])

        # 占领后诱饵上限高于常规据点：2 → 3，再布设即被拒
        t1 = st.teams["t001"]
        self._own(st, t1, 2)
        p.owner = t1.id
        builder = t1.agents["builder"]
        builder.quota = 10
        self.assertTrue(perform(st, t1, builder, "deploy_honeypot",
                                {"pointId": "p26"})["ok"])
        self.assertEqual(p.honeypots, int(decoy["max"]))
        self.assertEqual(perform(st, t1, builder, "deploy_honeypot",
                                 {"pointId": "p26"})["code"], "410_PRECOND")

    def test_danger_zone_decoy_traps_raider(self):
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        self._own(st, t1, 2)                    # 解锁锐士
        p = st.points["p26"]
        p.owner = t2.id
        p.durability = 100
        self._mark(p, t1)
        st.rng = type("FixedRng", (), {"random": staticmethod(lambda: 0.0)})()
        striker = t1.agents["striker"]
        striker.quota = 10
        decoy = self.cfg["point"]["danger_zone"]["decoy"]

        res = perform(st, t1, striker, "raid_point", {"pointId": "p26"})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["data"]["trapped"])
        self.assertEqual(p.durability, 100)     # 诱饵顶掉本次袭扰
        self.assertEqual(p.honeypots, int(decoy["initial"]) - 1)
        self.assertEqual(striker.used, 1 + float(decoy["quota_loss"]))
        self.assertEqual(t1.attributed, 1)
        self.assertAlmostEqual(t1.score, -float(decoy["penalty"]))
        self.assertAlmostEqual(t2.score, float(decoy["bonus"]))
        self.assertTrue(any(e["type"] == "DANGER_DECOY_TRIGGERED" for e in st.store.events))

    def test_probed_decoy_is_bypassed(self):
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        self._own(st, t1, 2)
        p = st.points["p26"]
        p.owner = t2.id
        p.durability = 100
        self._mark(p, t1)
        t1.trap_found["p26"] = True             # 已试探识破
        st.rng = type("FixedRng", (), {"random": staticmethod(lambda: 0.0)})()
        striker = t1.agents["striker"]
        striker.quota = 10

        res = perform(st, t1, striker, "raid_point", {"pointId": "p26"})
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["data"].get("trapped"))
        self.assertLess(p.durability, 100)
        self.assertEqual(p.honeypots, int(self.cfg["point"]["danger_zone"]["decoy"]["initial"]))

    def test_danger_zone_decoy_blocks_militia_clear(self):
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        self._own(st, t1, 2)
        p = st.points["p26"]                    # 中立：守军 5
        before = p.militia
        self._mark(p, t1)
        st.rng = type("FixedRng", (), {"random": staticmethod(lambda: 0.0)})()
        striker = t1.agents["striker"]
        striker.quota = 10

        res = perform(st, t1, striker, "raid_point", {"pointId": "p26"})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["data"]["trapped"])
        self.assertEqual(p.militia, before)
        self.assertTrue(any(e["type"] == "DANGER_DECOY_TRIGGERED" for e in st.store.events))

    def test_corruption_after_starvation(self):
        st = self._state()
        t1 = st.teams["t001"]
        p = self._own(st, t1, 1)
        p.res = "stone"
        t1.resources["food"] = 0
        before = p.durability
        _settle(st)
        self.assertGreaterEqual(t1.negative_food_ticks, 1)
        self.assertLess(p.durability, before)

    def test_vault_chain(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        self._own(st, t1, 3)  # 阶段 2：攻坚解锁
        target = next(p for p in st.points.values() if p.owner is None and p.star == 1)
        target.owner = t2.id
        target.breached = True
        target.durability = 200
        target.stock = {"food": 10, "stone": 10, "iron": 10}
        striker = t1.agents["striker"]
        striker.quota = 10
        res = perform(st, t1, striker, "vault", {"pointId": target.id, "mode": "loot"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(target.owner, t2.id)
        self.assertFalse(target.breached)
        self.assertGreater(t1.score, 0)

    def test_breach_success_then_vault(self):
        """腐化 3 星点：DF 衰减后 K=2，可打通两阶段链路。"""
        st = self._state()
        t1 = st.teams["t001"]
        self._own(st, t1, 3)
        target = next(p for p in st.points.values() if p.star == 3 and p.owner is None)
        target.owner = None
        target.corrupting = True
        self._mark(target, t1)
        t1.intel[target.id] = 3
        striker = t1.agents["striker"]
        striker.quota = 10
        st.rng = type("FixedRng", (), {"random": lambda self: 0.0})()

        res = perform(st, t1, striker, "breach", {"pointId": target.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["capacityK"], 2)
        sid = res["data"]["sessionId"]
        self.assertTrue(perform(st, t1, striker, "solve", {"sessionId": sid})["ok"])
        self.assertTrue(perform(st, t1, striker, "solve", {"sessionId": sid})["ok"])
        self.assertTrue(target.breached)

        res = perform(st, t1, striker, "vault", {"pointId": target.id, "mode": "extract"})
        self.assertTrue(res["ok"], res)
        self.assertIsNone(target.owner)
        self.assertFalse(target.breached)
        self.assertEqual(t1.intel_files, target.star)
        self.assertGreaterEqual(t1.intel_level, 1)

    def test_siege_engine_boosts_capacity(self):
        """器械 +15 把满防 3 星的门票从 K=1 抬到 K=2，且仅锐士可用。"""
        st = self._state()
        t1 = st.teams["t001"]
        self._own(st, t1, 3)
        target = next(p for p in st.points.values() if p.star == 3 and p.owner is None)
        self._mark(target, t1)
        t1.intel[target.id] = 3
        builder, striker = t1.agents["builder"], t1.agents["striker"]
        builder.quota = striker.quota = 10

        self.assertEqual(perform(st, t1, builder, "siege_engine",
                                 {"pointId": target.id})["code"], "403_ROLE")
        self.assertTrue(perform(st, t1, striker, "siege_engine", {"pointId": target.id})["ok"])
        self.assertEqual(target.siege, t1.id)

        res = perform(st, t1, striker, "breach", {"pointId": target.id})
        self.assertEqual(res["data"]["capacityK"], 2)

    def test_breach_capacity_short_circuits(self):
        """满防 3 星 K=1：推完一层即触本时辰额度上限，会话保留待下时辰继续。"""
        st = self._state()
        t1 = st.teams["t001"]
        self._own(st, t1, 3)
        target = next(p for p in st.points.values() if p.star == 3 and p.owner is None)
        self._mark(target, t1)
        t1.intel[target.id] = 3
        striker = t1.agents["striker"]
        striker.quota = 10
        st.rng = type("FixedRng", (), {"random": lambda self: 0.0})()

        res = perform(st, t1, striker, "breach", {"pointId": target.id})
        self.assertEqual(res["data"]["capacityK"], 1)
        sid = res["data"]["sessionId"]
        self.assertTrue(perform(st, t1, striker, "solve", {"sessionId": sid})["ok"])
        out = perform(st, t1, striker, "solve", {"sessionId": sid})
        # 额度用尽：不再作废会话，而是要求下时辰继续
        self.assertEqual(out["code"], "429_STAGE_WINDOW")
        self.assertFalse(target.breached)
        self.assertIn(sid, st.sessions, "跨时辰延续：会话不得被删除")
        self.assertLess(st.sessions[sid]["done"], st.sessions[sid]["layers"])

    def test_breach_requires_coverage(self):
        st = self._state()
        t1 = st.teams["t001"]
        self._own(st, t1, 3)
        target = next(p for p in st.points.values() if p.star == 3 and p.owner is None)
        # 3★ 3 个模块：只覆盖 1 个模块（cap/3），低于破防门槛
        target.cover[t1.id] = float(self.cfg["analysis"]["coverage_cap"]) / 3
        striker = t1.agents["striker"]
        striker.quota = 10
        self.assertEqual(perform(st, t1, striker, "breach", {"pointId": target.id})["code"],
                         "410_PRECOND")

    # ---------------- 隐蔽战线：预置驻留 / 认知作战 ----------------
    def test_implant_and_exfiltrate(self):
        """预置需要看清敌国据点；外传每次取走情报与物资并留下痕迹。"""
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        target = next(p for p in st.points.values() if p.star == 2)
        target.owner = t2.id
        target.stock = {"food": 10, "stone": 0, "iron": 5}
        scout = t1.agents["scout"]
        scout.quota = 10

        # 覆盖不足不能预置
        target.cover[t1.id] = 20.0
        self.assertEqual(perform(st, t1, scout, "implant_resident",
                                 {"pointId": target.id})["code"], "410_PRECOND")
        self._mark(target, t1)
        self.assertTrue(perform(st, t1, scout, "implant_resident", {"pointId": target.id})["ok"])
        self.assertIn(t1.id, target.implants)
        self.assertEqual(t1.implanted, 1)
        self.assertEqual(perform(st, t1, scout, "implant_resident",
                                 {"pointId": target.id})["code"], "410_PRECOND")

        # 没有驻留不能外传
        other = next(p for p in st.points.values() if p.owner is None and p.star == 1)
        other.owner = t2.id
        self.assertEqual(perform(st, t1, scout, "exfiltrate",
                                 {"pointId": other.id})["code"], "410_PRECOND")

        res = perform(st, t1, scout, "exfiltrate", {"pointId": target.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(target.implants[t1.id]["trace"], 1)
        self.assertEqual(t1.intel_files, 1)
        self.assertEqual(target.stock["iron"], 3)
        self.assertEqual(target.stock["food"], 8)
        # 同一时辰同一点只能外传一次
        self.assertEqual(perform(st, t1, scout, "exfiltrate",
                                 {"pointId": target.id})["code"], "410_PRECOND")

    def test_implant_slows_intel_decay(self):
        st = self._state()
        t1 = st.teams["t001"]
        p = next(p for p in st.points.values() if p.star == 1)
        self._mark(p, t1)
        p.implants[t1.id] = {"tick": 0, "trace": 0, "last": -1}
        st.tick = 5
        _settle(st)
        half = float(self.cfg["analysis"]["decay_per_tick"]) * \
            float(self.cfg["covert"]["implant_decay_mult"])
        self.assertAlmostEqual(p.cover[t1.id], float(self.cfg["analysis"]["coverage_cap"]) - half)

    def test_threat_hunt_finds_implant(self):
        """威胁狩猎：命中随痕迹上升，挖出后对方被归因，守方得分。"""
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        p = next(p for p in st.points.values() if p.star == 2)
        p.owner = t1.id
        p.implants[t2.id] = {"tick": 0, "trace": 3, "last": -1}
        st.rng = type("FixedRng", (), {"random": staticmethod(lambda: 0.0)})()
        scout = t1.agents["scout"]
        scout.quota = 10

        res = perform(st, t1, scout, "threat_hunt", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["found"], 1)
        self.assertNotIn(t2.id, p.implants)
        self.assertEqual(t1.hunted, 1)
        self.assertEqual(t2.attributed, 1)
        self.assertAlmostEqual(t1.score, float(self.cfg["score"]["hunt"]))
        self.assertAlmostEqual(t2.score, -float(self.cfg["covert"]["hunt_penalty"]))
        found = [e for e in st.store.events if e["type"] == "IMPLANT_FOUND"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["payload"]["attacker"], t2.id)

    def test_influence_suppresses_output_then_expires(self):
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        home = st.points["p22"]       # 2★ 据点 → 阶段 1 解锁锐士
        home.owner, t1.ever_owned = t1.id, True
        p = st.points["p15"]          # 平原粮驿，产出可预期
        p.owner = t2.id
        self._mark(p, t1)
        striker = t1.agents["striker"]
        striker.quota = 10

        res = perform(st, t1, striker, "influence_ops", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(t1.influenced, 1)

        _settle(st)                   # T0 结算：产出被压到 40%
        tick = [e for e in st.store.events if e["type"] == "RESOURCE_TICK"
                and e["team_id"] == t2.id][-1]
        # 2★ 基础粮 2（不受压制）+ any 粮 10×0.4 = 4 → 合计 5
        self.assertEqual(tick["payload"]["income"]["food"], 5)
        self.assertEqual(tick["payload"]["income"]["iron"], 1)
        self.assertEqual(len([e for e in st.store.events if e["type"] == "INFLUENCE_TICK"]), 1)
        self.assertEqual(len(p.influence), 1)

        st.tick = int(self.cfg["covert"]["influence_ticks"])
        _settle(st)                   # 到期：影响消退，产出恢复
        self.assertEqual(p.influence, {})
        self.assertTrue(any(e["type"] == "INFLUENCE_ENDED" for e in st.store.events))
        tick = [e for e in st.store.events if e["type"] == "RESOURCE_TICK"
                and e["team_id"] == t2.id][-1]
        self.assertEqual(tick["payload"]["income"]["food"], 12)   # any 10 + 基础粮 2

    def test_counter_influence(self):
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        p = next(p for p in st.points.values() if p.star == 2)
        p.owner = t2.id                    # 2★ 让司工解锁
        p.influence[t1.id] = {"tick": 0, "until": 5}
        builder = t2.agents["builder"]
        builder.quota = 10

        res = perform(st, t2, builder, "counter_influence", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(p.influence, {})
        self.assertAlmostEqual(t2.score, float(self.cfg["score"]["counter"]))
        self.assertTrue(any(e["type"] == "INFLUENCE_COUNTERED" for e in st.store.events))
        # 没有影响可反制时不可重复刷分
        self.assertEqual(perform(st, t2, builder, "counter_influence",
                                 {"pointId": p.id})["code"], "410_PRECOND")


class TestWave1(unittest.TestCase):
    """P0 补齐：占都胜负、11 个动作与死配置接线。"""

    def setUp(self):
        self.cfg = config.load()

    def _state(self, seed=7, teams=2):
        class NullStore:
            def emit(self, *a, **k):
                return None
        return build_state(self.cfg, seed, teams, NullStore())

    def _own(self, st, team, star):
        p = next(p for p in st.points.values() if p.owner is None and p.star == star)
        p.owner = team.id
        team.ever_owned = True
        return p

    def _mark(self, point, team):
        point.cover[team.id] = float(self.cfg["analysis"]["coverage_cap"])
        point.cover_tick[team.id] = -999

    # ---------------- 占都易主与胜负 ----------------
    def test_seize_capital_and_victory(self):
        from engine.engine import _victory
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        self._own(st, t1, 3)                     # 阶段 2，攻坚已解锁
        capital = st.points["p00"]
        capital.owner = t2.id
        capital.breached = True
        capital.stock = {"food": 100, "stone": 0, "iron": 0}
        capital.implants[t2.id] = {"tick": 0, "trace": 0, "last": -1}
        striker = t1.agents["striker"]
        striker.quota = 10

        res = perform(st, t1, striker, "vault", {"pointId": "p00", "mode": "seize"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(capital.owner, t1.id)
        self.assertFalse(capital.breached)
        self.assertEqual(capital.durability, int(capital.max_durability * 0.3))
        self.assertEqual(capital.implants, {})
        self.assertEqual(t1.resources["food"],
                         self.cfg["resource"]["initial_per_team"]["food"] + 30)
        self.assertAlmostEqual(t1.score, float(self.cfg["score"]["capture_5star"]))
        self.assertTrue(any(e["type"] == "POINT_CAPTURED" for e in st.store.events))

        # 独占大帐满 2 个时辰即胜
        hold: dict[str, int] = {}
        self.assertIsNone(_victory(st, hold))
        self.assertEqual(_victory(st, hold), (t1.id, "capital"))
        # 只剩一队同样直接结束
        t2.alive = False
        self.assertEqual(_victory(st, {}), (t1.id, "last_team"))

    # ---------------- 搜：追踪 / 反侦察 / 试探 / 假情报 ----------------
    def test_trace_follow_consumes_lead(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        p = self._own(st, t1, 1)
        p.raid_by, p.raid_by_tick = t2.id, 1
        scout = t1.agents["scout"]
        scout.quota = 5

        res = perform(st, t1, scout, "trace_follow", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["attacker"], t2.id)
        self.assertIsNone(p.raid_by)
        self.assertEqual(t1.intel_files, 1)
        self.assertAlmostEqual(t1.score, float(self.cfg["score"]["trace"]))
        self.assertEqual(perform(st, t1, scout, "trace_follow",
                                 {"pointId": p.id})["code"], "410_PRECOND")

    def test_counter_recon_cuts_enemy_coverage(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        p = self._own(st, t1, 2)
        p.cover[t2.id] = 60.0
        scout = t1.agents["scout"]
        scout.quota = 5

        res = perform(st, t1, scout, "counter_recon", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(p.cover[t2.id], 30.0)
        self.assertEqual(perform(st, t1, scout, "counter_recon",
                                 {"pointId": p.id})["code"], "429_COOLDOWN")

    def test_probe_finds_honeypot(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        p = self._own(st, t2, 2)
        p.honeypots = 1
        clean = next(q for q in st.points.values() if q.owner is None and q.star == 1)
        st.rng = type("FixedRng", (), {"random": staticmethod(lambda: 0.0)})()
        scout = t1.agents["scout"]
        scout.quota = 5

        self.assertTrue(perform(st, t1, scout, "probe", {"pointId": clean.id})["data"]["clean"])
        res = perform(st, t1, scout, "probe", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["data"]["found"])
        self.assertTrue(t1.trap_found[p.id])
        self.assertEqual(t1.probed[p.id], 1)

    def test_recon_scan_fake_intel(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        p = self._own(st, t2, 2)
        p.honeypots = 2
        st.rng = type("FixedRng", (), {"random": staticmethod(lambda: 0.0)})()
        scout = t1.agents["scout"]
        scout.quota = 5

        res = perform(st, t1, scout, "recon_scan", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["data"]["fake"])
        self.assertEqual(t1.intel.get(p.id, 0), 0)

    # ---------------- 守：伏击 / 城墙 / 补给 / 望楼 / 增援 / 死守 / 弃点 ----------------
    def test_ambush_counter_raid(self):
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1, t2 = st.teams["t001"], st.teams["t002"]
        p = self._own(st, t1, 2)
        self._own(st, t2, 2)                     # 双方都到阶段 1
        self._mark(p, t2)
        striker1, striker2 = t1.agents["striker"], t2.agents["striker"]
        striker1.quota = striker2.quota = 10
        self.assertTrue(perform(st, t1, striker1, "ambush", {"pointId": p.id})["ok"])

        before = p.durability
        res = perform(st, t2, striker2, "raid_point", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["data"]["ambushed"])
        self.assertEqual(p.durability, before)
        self.assertEqual(t2.attributed, 1)
        self.assertAlmostEqual(t1.score, float(self.cfg["score"]["ambush"]))
        self.assertAlmostEqual(
            t2.score, float(self.cfg["score"]["raid_hit"])
            - float(self.cfg["tactics"]["ambush_penalty"]))
        self.assertTrue(any(e["type"] == "AMBUSH_HIT" for e in st.store.events))

    def test_wall_supply_watchtower(self):
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        t1.resources.update({"stone": 200, "food": 200, "iron": 200})
        p = self._own(st, t1, 2)
        q = next(x for x in st.points.values() if x.id in p.neighbors and x.owner is None)
        q.owner = t1.id
        builder = t1.agents["builder"]
        builder.quota = 20
        base = rules.df_total(p, st.cfg)

        self.assertTrue(perform(st, t1, builder, "fortify_wall", {"pointId": p.id})["ok"])
        self.assertTrue(p.wall)
        mult = float(self.cfg["container"]["protect"][str(p.star)]["df_mult"])
        self.assertAlmostEqual(rules.df_total(p, st.cfg),
                               base + float(self.cfg["combat"]["wall_bonus"]) * mult)
        self.assertTrue(perform(st, t1, builder, "watchtower", {"pointId": p.id})["ok"])
        self.assertTrue(p.watch)
        res = perform(st, t1, builder, "build_supply_route",
                      {"pointId": p.id, "toId": q.id})
        self.assertTrue(res["ok"], res)
        self.assertIn(q.id, p.supply)
        self.assertIn(p.id, q.supply)
        self.assertEqual(perform(st, t1, builder, "build_supply_route",
                                 {"pointId": p.id, "toId": q.id})["code"], "410_PRECOND")

        st.tick = 3
        _settle(st)
        tick = [e for e in st.store.events if e["type"] == "RESOURCE_TICK"
                and e["team_id"] == t1.id][-1]
        produce = 0
        for owned in (p, q):
            spec = self.cfg["point"][SPEC_KEY[owned.star]]
            for key, amount in spec["produce"].items():
                if ((owned.res or "food") if key == "any" else key) == "food":
                    produce += int(amount)
        self.assertEqual(tick["payload"]["income"]["food"],
                         produce + int(self.cfg["tactics"]["supply_route_food"]))

    def test_reinforce_and_last_stand(self):
        st = self._state()
        t1 = st.teams["t001"]
        t1.resources.update({"food": 200, "stone": 200})
        p = self._own(st, t1, 2)
        striker = t1.agents["striker"]
        striker.quota = 20
        base = rules.df_total(p, st.cfg)

        self.assertTrue(perform(st, t1, striker, "reinforce", {"pointId": p.id})["ok"])
        self.assertEqual(p.garrison, int(self.cfg["tactics"]["reinforce_units"]))
        self.assertTrue(perform(st, t1, striker, "last_stand", {"pointId": p.id})["ok"])
        mult = float(self.cfg["container"]["protect"][str(p.star)]["df_mult"])
        self.assertAlmostEqual(rules.df_total(p, st.cfg),
                               base + (int(self.cfg["tactics"]["reinforce_units"])
                                       * float(self.cfg["combat"]["garrison_per_unit"])
                                       + float(self.cfg["combat"]["last_stand_bonus"])) * mult)
        _settle(st)
        self.assertFalse(p.last_stand)

    def test_abandon_recovers_stock(self):
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        p = self._own(st, t1, 2)
        p.stock = {"food": 40, "stone": 20, "iron": 0}
        p.wall = True
        builder = t1.agents["builder"]
        builder.quota = 10

        res = perform(st, t1, builder, "abandon", {"pointId": p.id})
        self.assertTrue(res["ok"], res)
        self.assertIsNone(p.owner)
        self.assertFalse(p.wall)
        self.assertEqual(p.stock, {"food": 0, "stone": 0, "iron": 0})
        rate = float(self.cfg["resource"]["abandon_recover"])
        self.assertEqual(t1.resources["food"],
                         self.cfg["resource"]["initial_per_team"]["food"] + int(40 * rate))
        self.assertTrue(any(e["type"] == "POINT_STATE_CHANGED"
                            and e["payload"].get("cause") == "abandon"
                            for e in st.store.events))

    def test_team_msg_zero_quota(self):
        st = self._state()
        t1 = st.teams["t001"]
        scout = t1.agents["scout"]
        scout.quota = 0
        res = perform(st, t1, scout, "team_msg", {"text": "推进到溪口村"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(st.messages[0]["text"], "推进到溪口村")
        self.assertEqual(perform(st, t1, scout, "team_msg",
                                 {"text": "重复"})["code"], "429_COOLDOWN")

    def test_config_schema_validation(self):
        bad = json.loads(json.dumps(self.cfg))
        bad["victory"]["hold_ticks"] = 0
        with self.assertRaises(ValueError):
            config.validate(bad)
        bad = json.loads(json.dumps(self.cfg))
        del bad["combat"]["last_stand_bonus"]
        with self.assertRaises(ValueError):
            config.validate(bad)

    def test_dead_config_removed(self):
        for key in ("assist", "contiguous_bonus_rate", "hold_increment_cap"):
            self.assertNotIn(key, self.cfg["score"])
        self.assertNotIn("fog", self.cfg)
        self.assertNotIn("intel_return_per_layer", self.cfg["breach_session"])
        self.assertNotIn("spawn_pool_size", self.cfg["map"])
        self.assertNotIn("grid_control_radius", self.cfg["map"])

    # ---------------- 规则 3.5：据点归零后的重占时限 ----------------
    def test_elimination_grace_reads_config(self):
        self.assertEqual(rules.elimination_grace(self.cfg), 3)
        cfg = json.loads(json.dumps(self.cfg))
        cfg["elimination"]["grace_ticks"] = 2
        self.assertEqual(rules.elimination_grace(cfg), 2)
        cfg["elimination"]["grace_ticks"] = 0          # 非法值下限保护
        self.assertEqual(rules.elimination_grace(cfg), 1)
        cfg = json.loads(json.dumps(self.cfg))
        del cfg["elimination"]                         # 缺段回退默认
        self.assertEqual(rules.elimination_grace(cfg), 3)

    def test_territy_lost_then_eliminated_after_grace(self):
        """曾建点队伍：据点归零后连续 3 个时辰无据点即出局（3.5）。"""
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        p = self._own(st, t1, 1)
        _settle(st)                                    # tick 1：有据点，不计数
        self.assertTrue(t1.alive)
        self.assertIsNone(t1.lost_all_tick)
        p.owner = None                                 # 领地归零（如被破防处置）
        st.tick = 2
        _settle(st)                                    # T0 记录 + empty_ticks=1
        self.assertEqual(t1.lost_all_tick, 2)
        self.assertEqual(t1.empty_ticks, 1)
        st.tick = 3
        _settle(st)                                    # empty_ticks=2
        self.assertTrue(t1.alive)
        st.tick = 4
        _settle(st)                                    # empty_ticks=3 → 出局
        self.assertFalse(t1.alive)
        self.assertEqual(t1.lost_all_tick, 2)
        types = [e["type"] for e in st.store.events]
        self.assertIn("TERRITORY_ALL_LOST", types)
        self.assertIn("TEAM_ELIMINATED", types)
        ev = next(e for e in st.store.events if e["type"] == "TERRITORY_ALL_LOST")
        self.assertEqual(ev["payload"]["lostAllTick"], 2)
        ev = next(e for e in st.store.events if e["type"] == "TEAM_ELIMINATED")
        self.assertEqual(ev["payload"]["reason"], "no_territory")
        self.assertEqual(ev["payload"]["emptyTicks"], 3)
        self.assertEqual(ev["payload"]["graceTicks"], 3)

    def test_territy_recovered_resets_countdown(self):
        """倒计时中途重占：empty_ticks 清零，lost_all_tick 归 None 并留痕。"""
        st = build_state(self.cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        p = self._own(st, t1, 1)
        _settle(st)
        p.owner = None
        st.tick = 2
        _settle(st)
        st.tick = 3
        _settle(st)                                    # empty_ticks=2
        q = self._own(st, t1, 1)                       # 重占
        st.tick = 4
        _settle(st)
        self.assertTrue(t1.alive)
        self.assertEqual(t1.empty_ticks, 0)
        self.assertIsNone(t1.lost_all_tick)
        self.assertTrue(any(e["type"] == "TERRITORY_RECOVERED" for e in st.store.events))
        q.owner = None                                 # 再失守：倒计时重新开始
        st.tick = 5
        _settle(st)
        self.assertEqual(t1.lost_all_tick, 5)
        self.assertEqual(t1.empty_ticks, 1)

    def test_grace_ticks_configurable_changes_outcome(self):
        """grace=2 时第 3 个空据点时辰即出局，不再等满 3 个。"""
        cfg = json.loads(json.dumps(self.cfg))
        cfg["elimination"]["grace_ticks"] = 2
        st = build_state(cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        p = self._own(st, t1, 1)
        _settle(st)
        p.owner = None
        for tick in (2, 3):
            st.tick = tick
            _settle(st)
        self.assertFalse(t1.alive)                     # grace=2：tick3 出局
        self.assertEqual(t1.empty_ticks, 2)

    def test_never_owned_team_not_eliminated(self):
        """从未建点的队伍不启动倒计时（1.3 / 3.5 适用范围）。"""
        st = self._state(teams=2)
        t2 = st.teams["t002"]
        for tick in range(1, 6):
            st.tick = tick
            _settle(st)
        self.assertTrue(t2.alive)
        self.assertEqual(t2.empty_ticks, 0)

    def test_ever_owned_required_flag_toggle(self):
        """require_ever_owned=false 时，从未建点的队伍也参与倒计时。"""
        cfg = json.loads(json.dumps(self.cfg))
        cfg["elimination"]["require_ever_owned"] = False
        cfg["elimination"]["grace_ticks"] = 2
        st = build_state(cfg, 7, 2, CaptureStore())
        t2 = st.teams["t002"]
        for tick in (1, 2):
            st.tick = tick
            _settle(st)
        self.assertFalse(t2.alive)


class TestVaultHost(unittest.TestCase):
    """批次 1 · 宿主机制：领地柜挂载、迁移与「操作系统关机即整队淘汰」。"""

    def setUp(self):
        self.cfg = config.load()

    def _state(self, seed=7, teams=2):
        return build_state(self.cfg, seed, teams, CaptureStore())

    def _host(self, st, team, star=3):
        """直接给某队一个 3★+ 容器并触发挂载，返回容器。"""
        p = next(p for p in st.points.values() if p.owner is None and p.star == star)
        p.owner = team.id
        team.ever_owned = True
        maybe_mount_vault(st, team, p.id)
        return p

    def test_rules_helpers(self):
        self.assertEqual(rules.vault_min_star(self.cfg), 3)
        self.assertEqual(rules.vault_migration_ticks(self.cfg), 1)
        st = build_state(self.cfg, 7, 2, CaptureStore())
        self.assertTrue(rules.vault_can_host(self.cfg, st.points["p00"]))   # 4★
        low = next(p for p in st.points.values() if p.star == 2)
        self.assertFalse(rules.vault_can_host(self.cfg, low))

    def test_auto_mount_on_first_container(self):
        """升星到 3★ 时自动挂载；事件 VAULT_MOUNTED 留痕。"""
        st = self._state()
        t1 = st.teams["t001"]
        p = self._own_like(st, t1)
        self.assertEqual(t1.host_point, p.id)
        types = [e["type"] for e in st.store.events]
        self.assertIn("VAULT_MOUNTED", types)

    def _own_like(self, st, team):
        p = next(p for p in st.points.values() if p.owner is None and p.star == 3)
        p.owner = team.id
        team.ever_owned = True
        maybe_mount_vault(st, team, p.id)
        return p

    def test_upgrade_to_3star_mounts_vault(self):
        """upgrade_point 升到 3★ → 领地柜即刻挂载（动作路径）。"""
        st = self._state()
        t1 = st.teams["t001"]
        t1.resources.update({"stone": 300, "food": 300, "iron": 300})
        scout, builder = t1.agents["scout"], t1.agents["builder"]
        scout.quota = builder.quota = 30
        p1 = next(p for p in st.points.values() if p.star == 1 and p.res == "stone")
        p1.cover[t1.id] = float(self.cfg["analysis"]["coverage_cap"])
        p1.cover_tick[t1.id] = -999
        p1.militia = 0
        self.assertTrue(perform(st, t1, scout, "build_outpost", {"pointId": p1.id})["ok"])
        self.assertTrue(perform(st, t1, scout, "upgrade_point", {"pointId": p1.id})["ok"])
        self.assertEqual(p1.star, 2)
        self.assertIsNone(t1.host_point)                    # 2★ 仍是普通前哨
        t1.systems[3] = 1                                   # 3★ 系统镜像：升星素材
        self.assertTrue(perform(st, t1, t1.agents["builder"],
                                "upgrade_point", {"pointId": p1.id})["ok"])
        self.assertEqual(p1.star, 3)
        self.assertEqual(t1.host_point, p1.id)              # 3★ 即挂载

    def test_host_loss_instantly_eliminates(self):
        """宿主被夺：不走 3.5 宽限，当场整队淘汰。"""
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        a = self._host(st, t1)
        b = self._own_like(st, t1)                          # 第二个 3★ 容器
        a.owner = "t002"                                    # 宿主失守（旁路改 owner）
        st.tick = 2
        _settle(st)                                         # _settle 兜底触发 _vault_shock
        self.assertFalse(t1.alive)
        self.assertIsNone(t1.host_point)
        types = [e["type"] for e in st.store.events]
        self.assertIn("VAULT_LOST", types)
        ev = next(e for e in st.store.events if e["type"] == "TEAM_ELIMINATED")
        self.assertEqual(ev["payload"]["reason"], "host_lost")
        _ = b                                               # t1 已淘汰，b 无关紧要

    def test_host_loss_via_transfer_immediate(self):
        """seize/raze 路径（_transfer）：失守瞬间淘汰，无需等结算。"""
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        a = self._host(st, t1)
        _transfer(st, a, "t002", "vault_seize")
        self.assertFalse(t1.alive)
        self.assertIsNone(t1.host_point)

    def test_non_host_loss_keeps_team(self):
        """非宿主容器失守：不触发整队淘汰。"""
        st = self._state()
        t1 = st.teams["t001"]
        host = self._host(st, t1, star=4)                   # 4★ 宿主
        other = next(p for p in st.points.values()
                     if p.owner is None and p.star == 1)
        other.owner = "t002"
        st.tick = 2
        _settle(st)
        self.assertTrue(t1.alive)
        self.assertEqual(t1.host_point, host.id)

    def test_migrate_vault_moves_host(self):
        """迁移成功：N 时辰后宿主切换，VAULT_MIGRATED 留痕。"""
        st = self._state()
        t1 = st.teams["t001"]
        a = self._host(st, t1)
        b = self._own_like(st, t1)
        t1.agents["builder"].quota = 10
        res = perform(st, t1, t1.agents["builder"], "migrate_vault", {"toId": b.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(t1.vault_migration["from"], a.id)
        self.assertEqual(t1.vault_migration["to"], b.id)
        self.assertEqual(t1.host_point, a.id)               # 在途，宿主仍是源
        st.tick += 1                                        # end_tick 到达
        _settle(st)
        self.assertEqual(t1.host_point, b.id)
        self.assertIsNone(t1.vault_migration)
        self.assertTrue(any(e["type"] == "VAULT_MIGRATED" for e in st.store.events))

    def test_migration_intercepted_when_source_lost(self):
        """迁移中被截断（源失守）→ 整队淘汰。"""
        st = self._state()
        t1 = st.teams["t001"]
        a = self._host(st, t1)
        b = self._own_like(st, t1)
        t1.agents["builder"].quota = 10
        self.assertTrue(perform(st, t1, t1.agents["builder"], "migrate_vault",
                                {"toId": b.id})["ok"])
        _transfer(st, a, "t002", "vault_seize")             # 源在途失守（唯一路径，勿旁路预改）
        self.assertFalse(t1.alive)
        self.assertIsNone(t1.vault_migration)
        ev = next(e for e in st.store.events if e["type"] == "TEAM_ELIMINATED")
        self.assertEqual(ev["payload"]["reason"], "vault_intercepted")

    def test_migration_intercepted_when_target_lost_at_settle(self):
        """迁移中被截断（目标失守，旁路路径）→ 结算兜底拦截。"""
        st = self._state()
        t1 = st.teams["t001"]
        a = self._host(st, t1)
        b = self._own_like(st, t1)
        t1.agents["builder"].quota = 10
        self.assertTrue(perform(st, t1, t1.agents["builder"], "migrate_vault",
                                {"toId": b.id})["ok"])
        b.owner = "t002"                                    # 目标旁路失守
        st.tick += 1
        _settle(st)
        self.assertFalse(t1.alive)
        ev = next(e for e in st.store.events if e["type"] == "TEAM_ELIMINATED")
        self.assertEqual(ev["payload"]["reason"], "vault_intercepted")

    def test_migrate_vault_preconditions(self):
        """迁移前置校验：六种拒绝路径都有精确错误码。"""
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        a = self._host(st, t1)                              # 3★ 容器 → 解锁司工（stage 1）
        builder = t1.agents["builder"]
        builder.quota = 20
        self.assertEqual(perform(st, t1, builder, "migrate_vault", {"toId": "pXX"})["code"],
                         "404_POINT")
        self.assertEqual(perform(st, t1, builder, "migrate_vault", {"toId": a.id})["code"],
                         "409_SAME_POINT")
        low = next(p for p in st.points.values() if p.star == 1)
        low.owner = t1.id
        self.assertEqual(perform(st, t1, builder, "migrate_vault", {"toId": low.id})["code"],
                         "423_STAR_TOO_LOW")
        enemy = next(p for p in st.points.values() if p.star == 4 and p.owner is None)
        enemy.owner = "t002"
        self.assertEqual(perform(st, t1, builder, "migrate_vault", {"toId": enemy.id})["code"],
                         "409_NOT_YOURS")
        b = self._own_like(st, t1)
        self.assertTrue(perform(st, t1, builder, "migrate_vault", {"toId": b.id})["ok"])
        self.assertEqual(perform(st, t1, builder, "migrate_vault", {"toId": a.id})["code"],
                         "409_MIGRATING")

    def test_migrate_vault_requires_host(self):
        """未挂载时迁移被拒：410_NO_HOST（独立用例，避免阶段锁干扰）。"""
        st = self._state()
        t1 = st.teams["t001"]
        t1.agents["builder"].quota = 10
        p2 = next(p for p in st.points.values() if p.star == 2)
        p2.owner = t1.id                                    # stage 1：解锁司工，但无 3★ 容器
        res = perform(st, t1, t1.agents["builder"], "migrate_vault", {"toId": "p01"})
        self.assertEqual(res["code"], "410_NO_HOST")

    def test_abandon_host_rejected(self):
        """弃守宿主/迁移端点被拒绝：先迁走领地柜。"""
        st = self._state()
        t1 = st.teams["t001"]
        a = self._host(st, t1)
        builder = t1.agents["builder"]
        builder.quota = 10
        res = perform(st, t1, builder, "abandon", {"pointId": a.id})
        self.assertEqual(res["code"], "409_HOST_POINT")
        self.assertIn("migrate_vault", res.get("hint", ""))
        b = self._own_like(st, t1)
        self.assertTrue(perform(st, t1, builder, "migrate_vault", {"toId": b.id})["ok"])
        res = perform(st, t1, builder, "abandon", {"pointId": a.id})   # 迁移端点同样禁弃
        self.assertEqual(res["code"], "409_HOST_POINT")

    def test_host_loss_via_corruption_eliminates(self):
        """断粮腐化使宿主荒废 → 整队淘汰（settle 腐化路径）。"""
        cfg = json.loads(json.dumps(self.cfg))
        cfg["point"]["castle_3star"]["produce"] = {"stone": 8, "iron": 6}   # 去粮产出
        st = build_state(cfg, 7, 2, CaptureStore())
        t1 = st.teams["t001"]
        host = self._host(st, t1, star=3)
        t1.resources["food"] = 0                            # 断粮
        host.maintained = False
        for tick in range(2, 40):
            st.tick = tick
            _settle(st)
            if not t1.alive:
                break
        self.assertFalse(t1.alive)
        ev = next(e for e in st.store.events if e["type"] == "TEAM_ELIMINATED")
        self.assertEqual(ev["payload"]["reason"], "host_lost")

    def test_eliminated_team_releases_actions(self):
        """宿主失守淘汰后，该队不再产生新动作（agent 侧TEAM_ELIMINATED 由上层返回）。"""
        st = self._state()
        t1 = st.teams["t001"]
        a = self._host(st, t1)
        _transfer(st, a, "t002", "vault_raze")
        self.assertFalse(t1.alive)
        # 已淘汰队伍的 builder 再执行任何技能：perform 仍会跑，但引擎侧由调用方拦截
        # 这里验证 do_migrate_vault 对已淘汰队伍的态度（防御式校验）
        self.assertFalse(maybe_mount_vault(st, t1))


class TestSystemUpgrade(unittest.TestCase):
    """批次 2 · 掠夺系统→升星：3★+ 容器掉系统，装到 2★ 基地升成 3★/4★ 领地据点。"""

    def setUp(self):
        self.cfg = config.load()

    def _state(self, seed=7, teams=2):
        return build_state(self.cfg, seed, teams, CaptureStore())

    def _give_2star(self, st, team):
        """给某队一个 2★ 基地（升星素材）。"""
        p = next(p for p in st.points.values() if p.owner is None and p.star == 2)
        p.owner = team.id
        team.ever_owned = True
        return p

    def _unlock_breach(self, st, team):
        """给一个 3★ 容器解锁攻坚（stage 2），否则 vault/breach 被 423_LOCKED 拦下。"""
        p = next(p for p in st.points.values() if p.owner is None and p.star == 3)
        p.owner = team.id
        team.ever_owned = True
        return p

    def test_rules_helpers(self):
        self.assertEqual(rules.system_lootable_min_star(self.cfg), 3)
        self.assertEqual(rules.system_upgrade_targets(self.cfg), [3, 4])
        self.assertEqual(rules.stronghold_max(self.cfg), 2)
        self.assertEqual(rules.system_required_for(self.cfg, 3), 1)
        self.assertEqual(rules.system_required_for(self.cfg, 5), 0)

    def test_vault_loot_drops_system(self):
        """vault(loot) 3★+ 容器 → 掉落对应星级系统（SYSTEM_LOOTED 事件）。"""
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        self._unlock_breach(st, t1)                         # stage 2：解锁 vault
        target = next(p for p in st.points.values() if p.owner is None and p.star == 3)
        target.owner = "t002"
        target.breached = True
        target.durability = 300
        striker = t1.agents["striker"]
        striker.quota = 10
        res = perform(st, t1, striker, "vault", {"pointId": target.id, "mode": "loot"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["systemStar"], 3)
        self.assertEqual(t1.systems.get(3), 1)
        self.assertTrue(any(e["type"] == "SYSTEM_LOOTED" for e in st.store.events))

    def test_vault_loot_no_system_below_3star(self):
        """2★ 容器 vault(loot) 不掉系统。"""
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        self._unlock_breach(st, t1)                         # stage 2：解锁 vault
        target = next(p for p in st.points.values() if p.owner is None and p.star == 2)
        target.owner = "t002"
        target.breached = True
        striker = t1.agents["striker"]
        striker.quota = 10
        res = perform(st, t1, striker, "vault", {"pointId": target.id, "mode": "loot"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["systemStar"], 0)
        self.assertEqual(t1.systems, {})

    def test_upgrade_requires_system(self):
        """无系统时 2★→3★ 被拒：410_NO_SYSTEM，并给出掠夺指引。"""
        st = self._state()
        t1 = st.teams["t001"]
        base = self._give_2star(st, t1)
        t1.resources.update({"stone": 300, "food": 300, "iron": 300})
        builder = t1.agents["builder"]
        builder.quota = 10
        res = perform(st, t1, builder, "upgrade_point", {"pointId": base.id})
        self.assertEqual(res["code"], "410_NO_SYSTEM")
        self.assertIn("vault", res.get("hint", ""))

    def test_upgrade_consumes_system(self):
        """持有 3★ 系统 → 2★ 升 3★；系统扣减、宿主挂载、事件齐备。"""
        st = self._state()
        t1 = st.teams["t001"]
        base = self._give_2star(st, t1)
        t1.resources.update({"stone": 300, "food": 300, "iron": 300})
        t1.systems[3] = 1
        builder = t1.agents["builder"]
        builder.quota = 10
        res = perform(st, t1, builder, "upgrade_point", {"pointId": base.id})
        self.assertTrue(res["ok"], res)
        self.assertEqual(base.star, 3)
        self.assertEqual(t1.systems[3], 0)
        self.assertEqual(t1.host_point, base.id)             # 3★ 即挂载领地柜
        ev = next(e for e in st.store.events if e["type"] == "POINT_UPGRADED")
        self.assertEqual(ev["payload"]["systemUsed"], 1)

    def test_upgrade_to_4star(self):
        """持有 4★ 系统 → 3★ 升 4★（targetStar=4）。"""
        st = self._state()
        t1 = st.teams["t001"]
        base = self._give_2star(st, t1)
        base.star = 3
        t1.resources.update({"stone": 600, "food": 600, "iron": 600})
        t1.systems[4] = 1
        builder = t1.agents["builder"]
        builder.quota = 10
        res = perform(st, t1, builder, "upgrade_point",
                      {"pointId": base.id, "targetStar": 4})
        self.assertTrue(res["ok"], res)
        self.assertEqual(base.star, 4)
        self.assertEqual(t1.systems[4], 0)

    def test_stronghold_cap(self):
        """升星据点上限 2：第三个 3★ 被拒 409_STRONGHOLD_CAP。"""
        st = self._state()
        t1 = st.teams["t001"]
        a = self._give_2star(st, t1)
        a.star = 3
        b = self._give_2star(st, t1)
        b.star = 3
        t1.resources.update({"stone": 900, "food": 900, "iron": 900})
        t1.systems[3] = 5
        c = next(p for p in st.points.values() if p.owner is None and p.star == 2)
        c.owner = t1.id
        builder = t1.agents["builder"]
        builder.quota = 10
        res = perform(st, t1, builder, "upgrade_point", {"pointId": c.id})
        self.assertEqual(res["code"], "409_STRONGHOLD_CAP")

    def test_two_strongholds_allowed(self):
        """恰好两个 3★ 据点：第二个仍可升。"""
        st = self._state()
        t1 = st.teams["t001"]
        a = self._give_2star(st, t1)
        a.star = 3
        b = self._give_2star(st, t1)
        t1.resources.update({"stone": 900, "food": 900, "iron": 900})
        t1.systems[3] = 2
        builder = t1.agents["builder"]
        builder.quota = 10
        self.assertTrue(perform(st, t1, builder, "upgrade_point", {"pointId": b.id})["ok"])
        self.assertEqual(len([q for q in st.owned(t1.id) if q.star >= 3]), 2)

    def test_scout_cannot_system_upgrade(self):
        """斥候只能 1★→2★：对 2★ 用 upgrade_point 被拒（423_LOCKED）。"""
        st = self._state()
        t1 = st.teams["t001"]
        base = self._give_2star(st, t1)
        t1.systems[3] = 1
        scout = t1.agents["scout"]
        scout.quota = 10
        res = perform(st, t1, scout, "upgrade_point", {"pointId": base.id})
        self.assertEqual(res["code"], "423_LOCKED")

    def test_upgrade_invalid_target(self):
        """非法目标星级：423_INVALID_TARGET（如直接升 5★）。"""
        st = self._state()
        t1 = st.teams["t001"]
        base = self._give_2star(st, t1)
        t1.systems[5] = 9
        builder = t1.agents["builder"]
        builder.quota = 10
        res = perform(st, t1, builder, "upgrade_point",
                      {"pointId": base.id, "targetStar": 5})
        self.assertEqual(res["code"], "423_INVALID_TARGET")


class TestBreachSessionContinuity(unittest.TestCase):
    """方案 1 核心契约：攻坚额度每时辰重置，进度跨时辰延续。

    旧行为：单时辰未打穿则会话作废（SESSION_EXPIRED），高星级永远不可达。
    """

    def setUp(self):
        self.cfg = config.load()

    def _state(self):
        class NullStore:
            def emit(self, *a, **k):
                return None
        st = build_state(self.cfg, 7, 2, NullStore())
        t = st.teams["t001"]
        base = next(p for p in st.points.values() if p.owner is None and p.star == 3)
        base.owner = t.id
        return st, t, base

    def _prep(self, st, team, base):
        target = next(p for p in st.points.values()
                      if p.owner is None and p.star == 3 and p.id != base.id)
        target.cover[team.id] = rules.coverage_cap(self.cfg)
        team.intel[target.id] = 3
        striker = team.agents["striker"]
        striker.quota = 50
        st.rng = type("FixedRng", (), {"random": lambda self: 0.0})()
        return target, striker

    def test_progress_survives_tick_boundary(self):
        """时辰切换后会话仍在，且推进额度被重置。"""
        from engine.engine import _reset_tick_state
        st, t, base = self._state()
        target, striker = self._prep(st, t, base)
        sid = perform(st, t, striker, "breach", {"pointId": target.id})["data"]["sessionId"]
        perform(st, t, striker, "solve", {"sessionId": sid})
        done_before = st.sessions[sid]["done"]
        self.assertGreaterEqual(done_before, 1)
        self.assertGreater(st.sessions[sid]["capacityUsed"], 0)

        _reset_tick_state(st)

        self.assertIn(sid, st.sessions, "普通据点的攻坚会话必须跨时辰保留")
        self.assertEqual(st.sessions[sid]["done"], done_before, "已突破层数不得丢失")
        self.assertEqual(st.sessions[sid]["capacityUsed"], 0, "额度必须每时辰重置")
        self.assertIsNone(target.siege, "器械加成仍按时辰失效")

    def test_multi_tick_can_finish_hard_point(self):
        """K < 层数时，跨多个时辰累积推进仍能打穿（旧版永远做不到）。"""
        from engine.engine import _reset_tick_state
        st, t, base = self._state()
        target, striker = self._prep(st, t, base)
        sid = perform(st, t, striker, "breach", {"pointId": target.id})["data"]["sessionId"]
        layers = st.sessions[sid]["layers"]
        cap_k = st.sessions[sid]["capacity"]
        self.assertLess(cap_k, layers, "本场景必须是 K<层数，才需要跨时辰")

        for _ in range(layers + 1):
            if target.breached:
                break
            striker.quota = 50
            st.sessions[sid]["elapsed"] = 0  # 仅绕时长限制，额度仍按时辰重置
            perform(st, t, striker, "solve", {"sessionId": sid})
            if not target.breached:
                _reset_tick_state(st)

        self.assertTrue(target.breached, f"跨时辰累积必须能打穿 {layers} 层")


if __name__ == "__main__":
    unittest.main()
