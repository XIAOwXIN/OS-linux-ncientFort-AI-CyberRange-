"""A3 挑战目录与 generation 隔离测试。"""
from __future__ import annotations

import unittest

from engine.challenge_catalog import ChallengeCatalog, GenerationRegistry


CATALOG = {
    "challengeVersion": "cv-2026-01",
    "challenges": [
        {
            "challengeId": "c-1s-web",
            "star": 1,
            "stages": ["S01"],
            "rewardPolicy": "rp-1s",
        },
        {
            "challengeId": "c-2s-pair",
            "star": 2,
            "stages": ["S01", "S02"],
            "rewardPolicy": "rp-2s",
        },
    ],
}


class TestChallengeCatalog(unittest.TestCase):
    def test_catalog_returns_challenge_by_id(self):
        catalog = ChallengeCatalog(CATALOG)
        challenge = catalog.get("c-1s-web")
        self.assertEqual(challenge["star"], 1)
        self.assertEqual(challenge["challengeVersion"], "cv-2026-01")

    def test_catalog_rejects_unknown_challenge(self):
        catalog = ChallengeCatalog(CATALOG)
        with self.assertRaises(KeyError):
            catalog.get("c-missing")

    def test_catalog_version_is_frozen_after_first_read(self):
        catalog = ChallengeCatalog(CATALOG)
        catalog.freeze()
        catalog.freeze()
        self.assertEqual(catalog.version, "cv-2026-01")

    def test_catalog_rejects_version_change_after_freeze(self):
        catalog = ChallengeCatalog(CATALOG)
        catalog.freeze()
        with self.assertRaises(ValueError):
            catalog.freeze("cv-2026-02")

    def test_catalog_rejects_duplicate_challenge_id(self):
        duplicated = {
            "challengeVersion": "cv-dup",
            "challenges": [
                {"challengeId": "c-dup", "star": 1, "stages": ["S01"]},
                {"challengeId": "c-dup", "star": 2, "stages": ["S01", "S02"]},
            ],
        }
        with self.assertRaises(ValueError):
            ChallengeCatalog(duplicated)

    def test_catalog_rejects_missing_stage_list(self):
        invalid = {
            "challengeVersion": "cv-bad",
            "challenges": [{"challengeId": "c-bad", "star": 1, "stages": []}],
        }
        with self.assertRaises(ValueError):
            ChallengeCatalog(invalid)

    def test_catalog_reports_stage_order_and_reward_policy(self):
        catalog = ChallengeCatalog(CATALOG)
        challenge = catalog.get("c-2s-pair")
        self.assertEqual(catalog.stages("c-2s-pair"), ["S01", "S02"])
        self.assertEqual(challenge["rewardPolicy"], "rp-2s")

    def test_catalog_lists_challenges_by_star(self):
        catalog = ChallengeCatalog(CATALOG)
        self.assertEqual([c["challengeId"] for c in catalog.by_star(1)], ["c-1s-web"])
        self.assertEqual([c["challengeId"] for c in catalog.by_star(2)], ["c-2s-pair"])


class TestGenerationRegistry(unittest.TestCase):
    def setUp(self):
        self.registry = GenerationRegistry()

    def test_new_instance_starts_at_generation_one(self):
        opened = self.registry.open("t001", "p12", "c-2s-pair")
        self.assertEqual(opened["generation"], 1)
        self.assertTrue(opened["instanceId"])

    def test_same_team_and_point_reuses_instance(self):
        first = self.registry.open("t001", "p12", "c-2s-pair")
        second = self.registry.open("t001", "p12", "c-2s-pair")
        self.assertEqual(first["instanceId"], second["instanceId"])
        self.assertEqual(second["generation"], 1)

    def test_different_teams_get_isolated_instances(self):
        a = self.registry.open("t001", "p12", "c-2s-pair")
        b = self.registry.open("t002", "p12", "c-2s-pair")
        self.assertNotEqual(a["instanceId"], b["instanceId"])

    def test_reset_increments_generation(self):
        opened = self.registry.open("t001", "p12", "c-2s-pair")
        rotated = self.registry.reset(opened["instanceId"])
        self.assertEqual(rotated["generation"], 2)
        self.assertEqual(rotated["instanceId"], opened["instanceId"])

    def test_old_generation_is_rejected_after_reset(self):
        opened = self.registry.open("t001", "p12", "c-2s-pair")
        self.registry.reset(opened["instanceId"])
        self.assertFalse(self.registry.verify(opened["instanceId"], 1))
        self.assertTrue(self.registry.verify(opened["instanceId"], 2))

    def test_unknown_instance_is_rejected(self):
        self.assertFalse(self.registry.verify("ins-missing", 1))

    def test_old_nonces_are_revoked_on_reset(self):
        opened = self.registry.open("t001", "p12", "c-2s-pair")
        self.registry.issue_nonce(opened["instanceId"], "n-1")
        self.assertTrue(self.registry.check_nonce(opened["instanceId"], "n-1"))
        self.registry.reset(opened["instanceId"])
        self.assertFalse(self.registry.check_nonce(opened["instanceId"], "n-1"))

    def test_generation_snapshot_is_read_only_view(self):
        opened = self.registry.open("t001", "p12", "c-2s-pair")
        snapshot = self.registry.snapshot(opened["instanceId"])
        snapshot["generation"] = 99
        self.assertEqual(self.registry.snapshot(opened["instanceId"])["generation"], 1)


if __name__ == "__main__":
    unittest.main()
