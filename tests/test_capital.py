import copy
import unittest

from engine import config, rules
from engine.actions import perform
from engine.engine import _reset_tick_state, _settle, _victory
from engine.state import build_state


class Store:
    def __init__(self):
        self.events = []

    def emit(self, tick, phase, type_, payload, **kwargs):
        self.events.append({"type": type_, "payload": payload})


class TestCapital(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.st = build_state(self.cfg, 7, 2, Store())
        self.team = self.st.teams["t001"]
        self.base = self.st.points["p03"]
        self.base.owner = self.team.id
        self.team.resources.update(food=1000, stone=1000, iron=1000)
        for agent in self.team.agents.values():
            agent.quota = 100
        self.capital = self.st.points["p00"]
        self.capital.cover[self.team.id] = 90
        self.capital.siege = self.team.id

    def breach(self):
        return perform(self.st, self.team, self.team.agents["striker"],
                       "breach", {"pointId": "p00"})

    def test_unique_five_star(self):
        self.assertEqual([p.id for p in self.st.points.values() if p.star == 5], ["p00"])
        self.assertGreater(self.capital.max_durability, self.st.points["p02"].max_durability)

    def test_requires_adjacent_foothold(self):
        self.base.owner = None
        self.st.points["p28"].owner = self.team.id
        self.assertEqual(self.breach()["code"], "410_NEED_FOOTHOLD")
        self.assertEqual(self.st.sessions, {})

    def test_requires_deep_intel(self):
        self.capital.cover[self.team.id] = 60
        self.assertEqual(self.breach()["code"], "410_NEED_CAPITAL_INTEL")

    def test_requires_siege(self):
        self.capital.siege = None
        self.assertEqual(self.breach()["code"], "410_NEED_SIEGE")

    def test_multistage_survives_tick_boundary_and_captures(self):
        class PassingRng:
            def random(self):
                return 0.0

        self.st.rng = PassingRng()
        result = self.breach()
        self.assertTrue(result["ok"], result)
        sid = result["data"]["sessionId"]
        stages = self.st.sessions[sid]["stages"]
        self.assertGreaterEqual(len(stages), 6)
        for index in range(len(stages)):
            if index:
                _reset_tick_state(self.st)
                self.st.tick += 1
                self.assertIn(sid, self.st.sessions)
            result = perform(self.st, self.team, self.team.agents["striker"],
                             "solve", {"sessionId": sid})
            self.assertTrue(result["ok"], result)
        self.assertTrue(self.capital.breached)
        result = perform(self.st, self.team, self.team.agents["striker"],
                         "vault", {"pointId": "p00", "mode": "seize"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.capital.owner, self.team.id)
        hold = {}
        self.assertIsNone(_victory(self.st, hold))
        self.assertEqual(_victory(self.st, hold), (self.team.id, "capital"))

    def test_losing_foothold_invalidates_session(self):
        result = self.breach()
        self.assertTrue(result["ok"], result)
        sid = result["data"]["sessionId"]
        self.base.owner = None
        self.st.points["p28"].owner = self.team.id
        result = perform(self.st, self.team, self.team.agents["striker"],
                         "solve", {"sessionId": sid})
        self.assertEqual(result["code"], "410_NEED_FOOTHOLD")
        self.assertNotIn(sid, self.st.sessions)

    def test_capital_produces_rich_resources(self):
        self.capital.owner = self.team.id
        _settle(self.st)
        event = next(e for e in self.st.store.events if e["type"] == "RESOURCE_TICK")
        self.assertGreaterEqual(event["payload"]["income"]["stone"], 30)
        self.assertGreaterEqual(event["payload"]["income"]["iron"], 30)

    def test_invalid_capital_config_rejected(self):
        bad = copy.deepcopy(self.cfg)
        bad["analysis"]["tier_max"] = 4
        with self.assertRaises(ValueError):
            config.validate(bad)

    def test_bot_can_continue_capital_session(self):
        from engine.bots import Bot
        sid = self.breach()["data"]["sessionId"]
        session = self.st.sessions[sid]
        session["done"] = 2
        session["capacityUsed"] = 0
        action = Bot(self.team, self.team.agents["striker"]).next_action(self.st)
        self.assertEqual(action, ("solve", {"sessionId": sid}))

    def test_stage_window_blocks_extra_attempts(self):
        sid = self.breach()["data"]["sessionId"]
        session = self.st.sessions[sid]
        session["capacityUsed"] = session["capacity"]
        result = perform(self.st, self.team, self.team.agents["striker"],
                         "solve", {"sessionId": sid})
        self.assertEqual(result["code"], "429_STAGE_WINDOW")
        self.assertIn(sid, self.st.sessions)

    def test_stage_names_must_match_layers(self):
        bad = copy.deepcopy(self.cfg)
        bad["breach_session"]["capital_stages"] = ["入口"]
        with self.assertRaises(ValueError):
            config.validate(bad)

    def test_normal_upgrade_cannot_create_five_star(self):
        self.team.systems[5] = 1
        result = perform(self.st, self.team, self.team.agents["builder"],
                         "upgrade_point", {"pointId": self.base.id, "targetStar": 5})
        self.assertEqual(result["code"], "423_INVALID_TARGET")
        self.assertEqual(self.base.star, 3)

    def test_capital_does_not_consume_normal_stronghold_slot(self):
        self.capital.owner = self.team.id
        base = self.st.points["p15"]
        base.owner = self.team.id
        self.team.systems[3] = 1
        result = perform(self.st, self.team, self.team.agents["builder"],
                         "upgrade_point", {"pointId": base.id})
        self.assertTrue(result["ok"], result)
        self.assertEqual(base.star, 3)

    def test_bot_does_not_reopen_exhausted_capital_session(self):
        from engine.bots import Bot
        sid = self.breach()["data"]["sessionId"]
        self.st.sessions[sid]["capacityUsed"] = self.st.sessions[sid]["capacity"]
        action = Bot(self.team, self.team.agents["striker"]).next_action(self.st)
        self.assertNotEqual(action, ("breach", {"pointId": "p00"}))

    def test_capital_does_not_drop_upgradeable_five_star_system(self):
        self.capital.breached = True
        result = perform(self.st, self.team, self.team.agents["striker"],
                         "vault", {"pointId": "p00", "mode": "loot"})
        self.assertTrue(result["ok"], result)
        self.assertNotIn(5, self.team.systems)
