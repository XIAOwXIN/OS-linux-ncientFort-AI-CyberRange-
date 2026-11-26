"""挑战目录与 generation 接入 AgentMatch 的端到端测试。"""
from __future__ import annotations

import unittest

from engine import agent as agent_mod
from engine import config


CATALOG = {
    "challengeVersion": "cv-test-01",
    "challenges": [
        {"challengeId": "c-1s-web", "star": 1, "stages": ["S01"]},
        {"challengeId": "c-2s-pair", "star": 2, "stages": ["S01", "S02"]},
    ],
}


class TestAgentChallengeBinding(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.match = agent_mod.AgentMatch(self.cfg, 7, 2)
        self.match.attach_catalog(CATALOG)
        self.team = next(iter(self.match.st.teams.values()))
        point = next(p for p in self.match.st.points.values() if p.star == 2)
        point.owner = self.team.id
        self.team.ever_owned = True
        self.agent = self.team.agents["scout"]

    def tearDown(self):
        self.match.close()

    def test_catalog_is_frozen_on_match_start(self):
        self.assertEqual(self.match.catalog.version, "cv-test-01")
        self.assertTrue(self.match.catalog.frozen)

    def test_reserve_binds_instance_and_generation(self):
        view = self.match.quota.reserve(
            team_id=self.team.id, agent_id=self.agent.id, skill="recon_area",
            cost=1.0, idempotency_key="k-bind", request_digest="d-bind")
        bound = self.match.bind_challenge(
            view["attemptId"], "c-2s-pair", point_id="p12")
        self.assertTrue(bound["ok"])
        self.assertEqual(bound["challenge"]["generation"], 1)
        self.assertTrue(bound["challenge"]["instanceId"])

    def test_bind_rejects_unknown_challenge(self):
        view = self.match.quota.reserve(
            team_id=self.team.id, agent_id=self.agent.id, skill="recon_area",
            cost=1.0, idempotency_key="k-unknown-c", request_digest="d-u")
        result = self.match.bind_challenge(view["attemptId"], "c-missing", point_id="p12")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "404_CHALLENGE")

    def test_bind_rejects_unknown_attempt(self):
        result = self.match.bind_challenge("a-missing", "c-2s-pair", point_id="p12")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "404_ATTEMPT")

    def test_bind_is_idempotent_for_same_attempt(self):
        view = self.match.quota.reserve(
            team_id=self.team.id, agent_id=self.agent.id, skill="recon_area",
            cost=1.0, idempotency_key="k-idem-bind", request_digest="d-i")
        first = self.match.bind_challenge(view["attemptId"], "c-2s-pair", point_id="p12")
        second = self.match.bind_challenge(view["attemptId"], "c-2s-pair", point_id="p12")
        self.assertTrue(second["ok"])
        self.assertEqual(first["challenge"]["instanceId"], second["challenge"]["instanceId"])

    def test_generation_rotation_revokes_bound_attempt(self):
        view = self.match.quota.reserve(
            team_id=self.team.id, agent_id=self.agent.id, skill="recon_area",
            cost=1.0, idempotency_key="k-rotate", request_digest="d-r")
        bound = self.match.bind_challenge(view["attemptId"], "c-2s-pair", point_id="p12")
        instance = bound["challenge"]["instanceId"]
        self.assertTrue(self.match.bind_valid(view["attemptId"]))
        self.match.rotate_generation(instance)
        self.assertFalse(self.match.bind_valid(view["attemptId"]))

    def test_old_generation_receipt_is_rejected(self):
        view = self.match.quota.reserve(
            team_id=self.team.id, agent_id=self.agent.id, skill="recon_area",
            cost=1.0, idempotency_key="k-old-gen", request_digest="d-o")
        bound = self.match.bind_challenge(view["attemptId"], "c-2s-pair", point_id="p12")
        instance = bound["challenge"]["instanceId"]
        self.match.rotate_generation(instance)
        self.assertFalse(self.match.accept_receipt(instance, 1))
        self.assertTrue(self.match.accept_receipt(instance, 2))

    def test_same_point_reuses_instance_across_attempts(self):
        first = self.match.quota.reserve(
            team_id=self.team.id, agent_id=self.agent.id, skill="recon_area",
            cost=1.0, idempotency_key="k-share-1", request_digest="d-s1")
        second = self.match.quota.reserve(
            team_id=self.team.id, agent_id=self.agent.id, skill="recon_area",
            cost=1.0, idempotency_key="k-share-2", request_digest="d-s2")
        a = self.match.bind_challenge(first["attemptId"], "c-1s-web", point_id="p12")
        b = self.match.bind_challenge(second["attemptId"], "c-1s-web", point_id="p12")
        self.assertEqual(a["challenge"]["instanceId"], b["challenge"]["instanceId"])

    def test_snapshot_exposes_catalog_and_bindings(self):
        view = self.match.quota.reserve(
            team_id=self.team.id, agent_id=self.agent.id, skill="recon_area",
            cost=1.0, idempotency_key="k-snapshot", request_digest="d-snapshot")
        self.match.bind_challenge(view["attemptId"], "c-2s-pair", point_id="p12")
        snapshot = self.match.snapshot()
        self.assertEqual(snapshot["challengeCatalog"]["version"], "cv-test-01")
        self.assertEqual(snapshot["challengeBindings"][0]["generation"], 1)


if __name__ == "__main__":
    unittest.main()
