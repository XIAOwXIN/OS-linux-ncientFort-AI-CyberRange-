from __future__ import annotations

import unittest

from engine import agent as agent_mod, config


class TestSingleAgentMode(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.cfg["match"]["agents_per_team"] = 1
        self.match = agent_mod.AgentMatch(self.cfg, 7, 4)
        self.registry = agent_mod.AgentRegistry()

    def tearDown(self):
        self.match.close()

    def _register_verified(self, name: str):
        ident = self.registry.register(model_group="deepseek", model_name="qa",
                                       model_url="", device_id=name, player_name=name)
        ident.verified = True
        return ident

    def test_four_external_agents_bind_to_four_teams(self):
        teams = []
        for index in range(4):
            ident = self._register_verified(f"qa-{index}")
            result = self.match.claim(ident, "all")
            self.assertTrue(result["ok"])
            teams.append(result["teamId"])
        self.assertEqual(teams, ["t001", "t002", "t003", "t004"])

    def test_fifth_agent_cannot_claim_single_agent_team(self):
        for index in range(4):
            ident = self._register_verified(f"qa-{index}")
            self.assertTrue(self.match.claim(ident, "all")["ok"])
        extra = self._register_verified("qa-extra")
        result = self.match.claim(extra, "all")
        self.assertFalse(result["ok"])
        self.assertIn(result["code"], {"NO_SLOT", "TEAM_FULL"})

    def test_single_agent_can_select_internal_role_context(self):
        ident = self._register_verified("qa-one")
        claimed = self.match.claim(ident, "all")
        self.assertTrue(claimed["ok"])
        self.assertEqual(ident.role, "all")
        for role in ("scout", "builder", "striker"):
            result = self.match.submit(ident, "team_msg", {"roleContext": role, "message": "ok"})
            self.assertNotEqual(result.get("code"), "403_ROLE")

    def test_duplicate_claim_for_same_agent_is_idempotent(self):
        ident = self._register_verified("qa-idem")
        first = self.match.claim(ident, "all")
        second = self.match.claim(ident, "all")
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertEqual(first["teamId"], second["teamId"])

    def test_single_agent_rejects_role_context_for_unrelated_skill(self):
        ident = self._register_verified("qa-role-boundary")
        self.assertTrue(self.match.claim(ident, "all")["ok"])
        result = self.match.submit(ident, "recon_scan", {"roleContext": "builder"})
        self.assertEqual(result["code"], "403_ROLE")

    def test_single_agent_async_reservation_uses_selected_role(self):
        ident = self._register_verified("qa-async-role")
        self.assertTrue(self.match.claim(ident, "all")["ok"])
        result = self.match.reserve_challenge(
            ident, "recon_scan", {"roleContext": "scout"}, "idem-async-role"
        )
        self.assertNotEqual(result.get("code"), "NO_SLOT")
        self.assertNotEqual(result.get("code"), "403_ROLE")

    def test_single_agent_role_context_must_match_skill_for_async_reservation(self):
        ident = self._register_verified("qa-invalid-async-role")
        self.assertTrue(self.match.claim(ident, "all")["ok"])
        result = self.match.reserve_challenge(
            ident, "recon_scan", {"roleContext": "builder"}, "idem-invalid-role"
        )
        self.assertEqual(result["code"], "403_ROLE")

    def test_single_agent_cannot_poll_another_team_attempt(self):
        first = self._register_verified("qa-owner")
        second = self._register_verified("qa-other")
        self.assertTrue(self.match.claim(first, "all")["ok"])
        self.assertTrue(self.match.claim(second, "all")["ok"])
        reserved = self.match.reserve_challenge(
            first, "recon_scan", {"roleContext": "scout"}, "idem-owner"
        )
        self.assertTrue(reserved["ok"])
        attempt_id = reserved["challenge"]["attemptId"]
        denied = self.match.poll_challenge_for(second, attempt_id)
        self.assertEqual(denied["code"], "404_ATTEMPT")


if __name__ == "__main__":
    unittest.main()
