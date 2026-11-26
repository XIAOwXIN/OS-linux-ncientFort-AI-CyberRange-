from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.playbook import PlaybookStore


class TestPlaybookStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PlaybookStore(Path(self.tmp.name) / "playbooks.sqlite3")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_submit_creates_pending_revision(self):
        result = self.store.submit("m-1", "t001", "侦察后优先攻坚", "agent-1", "k-1")
        self.assertEqual(result["status"], "PENDING")
        self.assertEqual(result["revision"], 1)
        self.assertTrue(result["contentHash"])

    def test_same_idempotency_is_replayed(self):
        first = self.store.submit("m-1", "t001", "方案", "agent-1", "k-2")
        second = self.store.submit("m-1", "t001", "方案", "agent-1", "k-2")
        self.assertEqual(first["playbookId"], second["playbookId"])
        self.assertTrue(second["idempotent"])

    def test_same_key_different_content_conflicts(self):
        self.store.submit("m-1", "t001", "方案一", "agent-1", "k-3")
        with self.assertRaises(ValueError):
            self.store.submit("m-1", "t001", "方案二", "agent-1", "k-3")

    def test_approve_then_freeze(self):
        item = self.store.submit("m-1", "t001", "方案", "agent-1", "k-4")
        approved = self.store.review("m-1", item["playbookId"], "APPROVED", "ok", "admin")
        self.assertEqual(approved["status"], "APPROVED")
        frozen = self.store.freeze("m-1", {"t001": item["playbookId"]}, "admin", "freeze-1")
        self.assertEqual(frozen["phase"], "RUNNING")
        self.assertEqual(self.store.mine("m-1", "t001")["status"], "FROZEN")

    def test_freeze_requires_all_expected_teams(self):
        item = self.store.submit("m-1", "t001", "方案", "agent-1", "k-5")
        self.store.review("m-1", item["playbookId"], "APPROVED", "ok", "admin")
        with self.assertRaises(ValueError):
            self.store.freeze("m-1", {"t001": item["playbookId"], "t002": "missing"},
                              "admin", "freeze-2")

    def test_frozen_playbook_cannot_change(self):
        item = self.store.submit("m-1", "t001", "方案", "agent-1", "k-6")
        self.store.review("m-1", item["playbookId"], "APPROVED", "ok", "admin")
        self.store.freeze("m-1", {"t001": item["playbookId"]}, "admin", "freeze-3")
        with self.assertRaises(ValueError):
            self.store.submit("m-1", "t001", "新方案", "agent-1", "k-7")

    def test_rejected_revision_keeps_reason(self):
        item = self.store.submit("m-1", "t001", "方案", "agent-1", "k-8")
        result = self.store.review("m-1", item["playbookId"], "REJECTED", "需补充边界", "admin")
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reviewReason"], "需补充边界")

    def test_review_rejects_superseded_revision(self):
        old = self.store.submit("m-1", "t001", "旧方案", "agent", "old")
        self.store.submit("m-1", "t001", "新方案", "agent", "new")
        with self.assertRaises(ValueError):
            self.store.review("m-1", old["playbookId"], "APPROVED", "ok", "admin")
        self.assertEqual(self.store.get("m-1", old["playbookId"])["status"], "PENDING")

    def test_rejection_requires_nonblank_reason(self):
        item = self.store.submit("m-1", "t001", "方案", "agent", "reason")
        for reason in ("", "  ", None, 42):
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                self.store.review("m-1", item["playbookId"], "REJECTED", reason, "admin")

    def test_freeze_rejects_empty_or_partial_latest_set(self):
        item = self.store.submit("m-1", "t001", "方案", "agent", "one")
        self.store.review("m-1", item["playbookId"], "APPROVED", "ok", "admin")
        self.store.submit("m-1", "t002", "方案", "agent", "two")
        for expected in ({}, {"t001": item["playbookId"]}, [], None):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                self.store.freeze("m-1", expected, "admin", "freeze-partial")
        self.assertEqual(self.store.mine("m-1", "t001")["status"], "APPROVED")

    def test_freeze_rejects_approved_but_superseded_revision(self):
        old = self.store.submit("m-1", "t001", "旧", "agent", "old")
        self.store.review("m-1", old["playbookId"], "APPROVED", "ok", "admin")
        self.store.submit("m-1", "t001", "新", "agent", "new")
        with self.assertRaises(ValueError):
            self.store.freeze("m-1", {"t001": old["playbookId"]}, "admin", "freeze-old")

    def test_freeze_retry_must_match_frozen_versions(self):
        item = self.store.submit("m-1", "t001", "方案", "agent", "retry")
        expected = {"t001": item["playbookId"]}
        self.store.review("m-1", item["playbookId"], "APPROVED", "ok", "admin")
        self.store.freeze("m-1", expected, "admin", "freeze-retry")
        self.assertTrue(self.store.freeze("m-1", expected, "admin", "freeze-retry")["idempotent"])
        with self.assertRaises(ValueError):
            self.store.freeze("m-1", {"t001": "different"}, "admin", "freeze-retry")

    def test_restart_preserves_frozen_content(self):
        item = self.store.submit("m-1", "t001", "方案", "agent-1", "k-9")
        self.store.review("m-1", item["playbookId"], "APPROVED", "ok", "admin")
        self.store.freeze("m-1", {"t001": item["playbookId"]}, "admin", "freeze-4")
        self.store.close()
        self.store = PlaybookStore(Path(self.tmp.name) / "playbooks.sqlite3")
        self.assertEqual(self.store.mine("m-1", "t001")["content"], "方案")


if __name__ == "__main__":
    unittest.main()
