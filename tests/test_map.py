"""地图模块验收：固定路网、地形代价与中立守军。"""
import unittest

from engine import config, rules
from engine.map import (CROSSINGS, EAST_BANK, GATE_IDS, POINTS, ROADS, WEST_BANK,
                        all_edges, build_neighbors, needs_crossing, path_through,
                        shortest_path, steps)
from engine.actions import perform
from engine.state import build_state


class NullStore:
    def emit(self, *a, **k):
        return None


class ListStore:
    """收集事件，用于校验专用事件是否落库。"""

    def __init__(self):
        self.events = []

    def emit(self, tick, phase, type_, payload, team_id=None, agent_id=None):
        self.events.append({"type": type_, "payload": payload, "team": team_id})


class TestMap(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def _state(self):
        return build_state(self.cfg, 7, 2, NullStore())

    def test_geometry_and_terrain(self):
        self.assertEqual(len(POINTS), 30)
        self.assertEqual(len({p["id"] for p in POINTS}), 30)
        terrains = self.cfg["map"]["terrain"]
        for p in POINTS:
            self.assertIn(p["terrain"], terrains, p)
        counts = {}
        for p in POINTS:
            counts[p["star"]] = counts.get(p["star"], 0) + 1
        self.assertEqual(counts, {0: 1, 1: 16, 2: 6, 3: 2, 4: 4, 5: 1})
        # 神兵坛为 0★ 高危区，必须有独立配置而不是贴图
        self.assertEqual(set(self.cfg["map"]["points"]), {"0", "1", "2", "3", "4", "5"})
        self.assertIn("danger_zone", self.cfg["point"])
        self.assertIn("0", self.cfg["container"]["protect"])
        self.assertIn("0", self.cfg["map"]["neutral_garrison"])
        self.assertIn("capture_0star", self.cfg["score"])

    def test_gates_are_pass_points(self):
        gates = {p["id"] for p in POINTS if p.get("gate")}
        self.assertEqual(gates, {"p18", "p19"})
        self.assertEqual(set(GATE_IDS), gates)
        for p in POINTS:
            if p["id"] in GATE_IDS:
                self.assertEqual(p["terrain"], "pass", p["id"])
        self.assertIn("pass", self.cfg["map"]["terrain"])

    def test_roads_are_symmetric_and_connected(self):
        graph = build_neighbors()
        for a, b in ROADS:
            self.assertIn(b, graph[a])
            self.assertIn(a, graph[b])
        for p in POINTS:
            self.assertGreaterEqual(steps("p00", p["id"]), 0, p["id"])
        self.assertEqual(len(EAST_BANK) + len(WEST_BANK) + len(CROSSINGS), len(POINTS))
        self.assertFalse(EAST_BANK & WEST_BANK)
        self.assertFalse((EAST_BANK | WEST_BANK) & CROSSINGS)

    def test_terrain_has_real_effects(self):
        st = self._state()
        forest = st.points["p06"]
        plain = st.points["p03"]
        # 有主才享受地形守备加成；中立废墟不吃地形
        before = rules.df_total(forest, self.cfg)
        forest.owner = "t001"
        self.assertGreater(rules.df_total(forest, self.cfg), before)
        plain_owner_none = rules.df_total(plain, self.cfg)
        plain.owner = "t001"
        self.assertEqual(rules.df_total(plain, self.cfg), plain_owner_none)
        plain.owner = None
        # 袭扰折减与产出修正
        self.assertLess(rules.terrain_raid(self.cfg, forest), 1.0)
        self.assertEqual(rules.terrain_raid(self.cfg, plain), 1.0)
        self.assertLess(rules.terrain_output(self.cfg, forest, "stone"), 1.0)
        self.assertGreater(rules.terrain_output(self.cfg, st.points["p17"], "iron"), 1.0)
        self.assertGreater(rules.terrain_output(self.cfg, st.points["p02"], "food"), 1.0)

    def test_river_crossing_penalty(self):
        self.assertTrue(needs_crossing({"p03"}, "p06"))
        self.assertFalse(needs_crossing({"p03", "p04"}, "p06"))
        self.assertFalse(needs_crossing({"p03", "p06"}, "p10"))
        self.assertFalse(needs_crossing({"p03"}, "p04"))     # 渡口本身是桥头
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        st.points["p01"].owner = t1.id                 # 东岸据点
        target = st.points["p05"]                       # 西岸有主据点
        target.owner = t2.id
        base = rules.attack_power(self.cfg, 3, 1, siege=True)
        crossed = rules.breach_ai(self.cfg, t1, st.points, target, 3, 1, siege=True)
        self.assertEqual(crossed, base - self.cfg["map"]["river_cross_penalty"])
        st.points["p04"].owner = t1.id                  # 控制古渡口后不再受罚
        self.assertEqual(rules.breach_ai(self.cfg, t1, st.points, target, 3, 1, siege=True), base)
        target.owner = None                             # 中立废墟不吃渡河惩罚
        self.assertEqual(rules.breach_ai(self.cfg, t1, st.points, target, 3, 1, siege=True), base)

    def test_edges_have_positive_cost(self):
        edges = all_edges(self.cfg)
        self.assertEqual(len(edges), len(ROADS))
        self.assertTrue(all(e["cost"] > 0 for e in edges))
        self.assertEqual(edges, all_edges(self.cfg))

    def test_shortest_path_is_deterministic(self):
        first = shortest_path("p06", "p09", self.cfg)
        second = shortest_path("p06", "p09", self.cfg)
        self.assertEqual(first, second)
        self.assertEqual(first["path"][0], "p06")
        self.assertEqual(first["path"][-1], "p09")
        self.assertGreater(first["cost"], 0)

    def test_shortest_path_can_avoid_enemy_gate(self):
        direct = shortest_path("p00", "p04", self.cfg)
        self.assertEqual(path_through(direct["path"]), ["p18"])
        detour = shortest_path("p00", "p04", self.cfg, avoid={"p18"})
        self.assertEqual(detour["path"][0], "p00")
        self.assertEqual(detour["path"][-1], "p04")
        self.assertNotIn("p18", detour["path"])
        self.assertGreater(detour["cost"], direct["cost"])
        # 起点/终点本身被禁用时视为不可达
        self.assertIsNone(shortest_path("p18", "p04", self.cfg, avoid={"p18"})["cost"])

    def test_gate_terrain_changes_defense_and_raid(self):
        st = self._state()
        gate = st.points["p18"]
        plain = st.points["p15"]          # 同为 2★ 的平原据点，仅地形不同
        gate.owner = plain.owner = "t001"
        self.assertGreater(rules.df_total(gate, self.cfg), rules.df_total(plain, self.cfg))
        self.assertLess(rules.terrain_raid(self.cfg, gate), 1.0)
        self.assertTrue(gate.gate)
        self.assertFalse(plain.gate)

    def test_gate_attack_penalty(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        st.points["p00"].owner = t1.id
        target = st.points["p04"]                 # 渡口，不触发渡河惩罚
        target.owner = t2.id
        st.points["p18"].owner = t2.id            # 敌控虎牢关，最省路线必经
        base = rules.attack_power(self.cfg, 3, 1, siege=True)
        self.assertEqual(rules.breach_ai(self.cfg, t1, st.points, target, 3, 1, siege=True),
                         base - self.cfg["map"]["gate_penalty"])
        # 攻打的正是关隘本身：同样受罚
        self.assertEqual(rules.breach_ai(self.cfg, t1, st.points, st.points["p18"], 3, 1,
                                         siege=True), base - self.cfg["map"]["gate_penalty"])
        st.points["p18"].owner = t1.id             # 己方控关，惩罚消失
        self.assertEqual(rules.breach_ai(self.cfg, t1, st.points, target, 3, 1, siege=True), base)
        st.points["p18"].owner = None              # 中立关隘不封锁
        self.assertEqual(rules.breach_ai(self.cfg, t1, st.points, target, 3, 1, siege=True), base)

    def test_supply_plan_uses_shortest_path_and_gates(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        st.points["p00"].owner = t1.id
        st.points["p04"].owner = t1.id
        plan = rules.supply_plan(self.cfg, st.points, t1.id, "p00", "p04")
        self.assertTrue(plan["ok"], plan)
        self.assertEqual(plan["path"], ["p00", "p18", "p04"])
        self.assertFalse(plan["detour"])
        # 敌方控关：绕行路线超出段数/代价上限，必须拒绝
        st.points["p18"].owner = t2.id
        blocked = rules.supply_plan(self.cfg, st.points, t1.id, "p00", "p04")
        self.assertFalse(blocked["ok"])
        self.assertNotIn("p18", blocked["path"])
        self.assertIn(blocked["reason"], {"gate_blocked", "too_long", "too_costly"})
        # 非法输入
        self.assertEqual(rules.supply_plan(self.cfg, st.points, t1.id, "p00", "p00")["reason"],
                         "same_point")
        self.assertEqual(rules.supply_plan(self.cfg, st.points, t1.id, "p00", "p06")["reason"],
                         "not_owned")

    def test_supply_plan_rejects_enemy_territory(self):
        st = self._state()
        t1, t2 = st.teams["t001"], st.teams["t002"]
        st.points["p00"].owner = t1.id
        st.points["p05"].owner = t1.id
        st.points["p02"].owner = t2.id             # 最省路线中途穿越敌占点
        plan = rules.supply_plan(self.cfg, st.points, t1.id, "p00", "p05")
        self.assertFalse(plan["ok"])
        self.assertEqual(plan["reason"], "enemy_territory")

    def test_supply_route_blocked_writes_dedicated_event(self):
        store = ListStore()
        st = build_state(self.cfg, 7, 2, store)
        t1, t2 = st.teams["t001"], st.teams["t002"]
        st.points["p00"].owner = t1.id
        st.points["p04"].owner = t1.id
        st.points["p18"].owner = t2.id
        t1.ever_owned = True
        t1.resources["stone"] = 50
        builder = t1.agents["builder"]
        builder.quota = 10
        res = perform(st, t1, builder, "build_supply_route", {"pointId": "p00", "toId": "p04"})
        self.assertFalse(res["ok"])
        self.assertNotIn("p04", st.points["p00"].supply)
        types = [e["type"] for e in store.events]
        self.assertIn("SUPPLY_ROUTE_BLOCKED", types)
        self.assertNotIn("PRECOND_FAILED", types)

    def test_neutral_garrison_blocks_outpost(self):
        st = self._state()
        t1 = st.teams["t001"]
        home = next(p for p in st.points.values() if p.owner is None and p.star == 2)
        home.owner = t1.id            # 2★ 据点 → 解锁司工/锐士
        t1.ever_owned = True
        target = st.points["p22"]
        self.assertEqual(target.militia, int(self.cfg["map"]["neutral_garrison"]["2"]))
        target.cover[t1.id] = float(self.cfg["analysis"]["coverage_cap"])
        target.cover_tick[t1.id] = -999

        builder, striker = t1.agents["builder"], t1.agents["striker"]
        builder.quota = striker.quota = 10
        self.assertEqual(perform(st, t1, builder, "build_outpost",
                                 {"pointId": target.id})["code"], "409_MILITIA")

        for tick in range(target.militia):
            st.tick = tick
            self.assertTrue(perform(st, t1, striker, "raid_point",
                                    {"pointId": target.id})["ok"])
        self.assertEqual(target.militia, 0)
        self.assertTrue(perform(st, t1, builder, "build_outpost",
                                {"pointId": target.id})["ok"])
        self.assertEqual(target.owner, t1.id)


if __name__ == "__main__":
    unittest.main()
