from __future__ import annotations

import unittest

from engine.c3_verifier import EvidenceStore, ProtectedCollector, TrustedVerifier


class TestC3Verifier(unittest.TestCase):
    def setUp(self):
        self.context = {
            "attemptId": "a-1", "matchId": "m-1", "teamId": "t001",
            "agentId": "agent-1", "pointId": "p12", "instanceId": "ins-1",
            "generation": 1, "challengeId": "c-1s-web",
            "challengeVersion": "cv-1", "stageId": "S01",
        }
        self.store = EvidenceStore()
        self.collector = ProtectedCollector(lambda req: {"sample": "pass"},
                                            {"collector-1": b"collector-secret"},
                                            "collector-1", "pc-1")
        self.verifier = TrustedVerifier(self.store, {"verifier-1": "verifier-secret"},
                                        "verifier-1", "vf-1",
                                        current_generation=lambda instance: 1,
                                        collector_keys=self.collector.keys)

    def test_collector_evidence_is_signed_and_verifiable(self):
        evidence = self.collector.collect(self.context)
        self.assertTrue(self.collector.verify(evidence))
        self.assertEqual(evidence["generation"], 1)

    def test_modified_evidence_digest_is_rejected(self):
        evidence = self.collector.collect(self.context)
        evidence["observedState"]["sample"] = "tampered"
        self.assertFalse(self.collector.verify(evidence))

    def test_verified_collector_and_execution_pass(self):
        evidence = self.collector.collect(self.context)
        self.store.add(evidence)
        self.store.add({**self.context, "evidenceId": "ev-tool", "evidenceType": "tool_execution",
                        "sourceId": "exec-1", "payload": {"status": "SUCCEEDED"},
                        "payloadDigest": "trusted-tool"})
        receipt = self.verifier.verify({**self.context, "executionIds": ["exec-1"]},
                                       caller="verifier-1")
        self.assertEqual(receipt["decision"], "PASS")
        self.assertTrue(receipt["signature"])

    def test_missing_collector_returns_pending(self):
        self.store.add({**self.context, "evidenceId": "ev-tool", "evidenceType": "tool_execution",
                        "sourceId": "exec-1", "payload": {"status": "SUCCEEDED"},
                        "payloadDigest": "trusted-tool"})
        receipt = self.verifier.verify({**self.context, "executionIds": ["exec-1"]},
                                       caller="verifier-1")
        self.assertEqual(receipt["decision"], "PENDING")

    def test_failed_target_returns_fail(self):
        evidence = self.collector.collect(self.context)
        evidence["observedState"]["sample"] = "fail"
        evidence = self.collector.resign(evidence)
        self.store.add(evidence)
        self.store.add({**self.context, "evidenceId": "ev-tool", "evidenceType": "tool_execution",
                        "sourceId": "exec-1", "payload": {"status": "SUCCEEDED"},
                        "payloadDigest": "trusted-tool"})
        receipt = self.verifier.verify({**self.context, "executionIds": ["exec-1"]},
                                       caller="verifier-1")
        self.assertEqual(receipt["decision"], "FAIL")

    def test_non_verifier_cannot_write_receipt(self):
        with self.assertRaises(PermissionError):
            self.verifier.verify(self.context, caller="agent-1")

    def test_old_generation_is_rejected(self):
        evidence = self.collector.collect(self.context)
        self.store.add(evidence)
        with self.assertRaises(PermissionError):
            self.verifier.verify({**self.context, "generation": 2}, caller="verifier-1")

    def test_verification_is_idempotent(self):
        evidence = self.collector.collect(self.context)
        self.store.add(evidence)
        first = self.verifier.verify(self.context, caller="verifier-1")
        second = self.verifier.verify(self.context, caller="verifier-1")
        self.assertEqual(first["receiptId"], second["receiptId"])

    def test_pending_is_not_a_valid_receipt(self):
        receipt = self.verifier.verify(self.context, caller="verifier-1")
        self.assertFalse(self.verifier.accept(receipt))


if __name__ == "__main__":
    unittest.main()
