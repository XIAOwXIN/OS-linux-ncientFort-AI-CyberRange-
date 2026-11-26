from __future__ import annotations

import unittest

from engine import config, rules
from engine.actions import perform
from engine.bots import Bot
from engine.state import build_state


class Store:
    def __init__(self):
        self.events = []

    def emit(self, *args, **kwargs):
        if len(args) >= 3:
            self.events.append(args[2])


class TestBotBreachChain(unittest.TestCase):
    def _state(self, iron, quota):
        st = build_state(config.load(), 7, 2, Store())
        team = st.teams["t001"]
        home = next(p for p in st.points.values() if p.star == 3)
        home.owner = team.id
        team.ever_owned = True
        target = next(p for p in st.points.values()
                      if p.star == 3 and p.owner is None)
        target.cover[team.id] = rules.coverage_cap(st.cfg)
        target.defense = 1
        team.resources["iron"] = iron
        team.pool = 0
        agent = team.agents["striker"]
        agent.quota, agent.used = quota, 0
        return st, team, agent, target

    def test_deploy_then_breach_with_remaining_iron(self):
        st, team, agent, target = self._state(13, 20)
        bot = Bot(team, agent)
        action = bot.next_action(st)
        self.assertEqual(action[0], "siege_engine")
        self.assertTrue(perform(st, team, agent, *action)["ok"])
        action = bot.next_action(st)
        self.assertEqual(action, ("breach", {"pointId": target.id}))
        self.assertTrue(perform(st, team, agent, *action)["ok"])
        self.assertIn("BREACH_STARTED", st.store.events)

    def test_deploy_then_breach_with_remaining_quota(self):
        st, team, agent, target = self._state(100, 4)
        bot = Bot(team, agent)
        action = bot.next_action(st)
        self.assertEqual(action[0], "siege_engine")
        self.assertTrue(perform(st, team, agent, *action)["ok"])
        action = bot.next_action(st)
        self.assertEqual(action, ("breach", {"pointId": target.id}))


if __name__ == "__main__":
    unittest.main()
