from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path


class RewardLedger:
    def __init__(self, path: str | Path, current_generation, receipt_validator=None):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS reward_operations (
                idempotency_key TEXT PRIMARY KEY, request_digest TEXT NOT NULL,
                result_json TEXT NOT NULL, created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reward_grants (
                reward_id TEXT PRIMARY KEY, receipt_id TEXT NOT NULL UNIQUE,
                match_id TEXT NOT NULL, team_id TEXT NOT NULL, instance_id TEXT NOT NULL,
                generation INTEGER NOT NULL, reward_slot TEXT NOT NULL,
                amount INTEGER NOT NULL, source_item_id TEXT NOT NULL UNIQUE,
                created_at REAL NOT NULL,
                UNIQUE(match_id, team_id, instance_id, generation, reward_slot)
            );
            CREATE TABLE IF NOT EXISTS inventory_entries (
                source_item_id TEXT PRIMARY KEY, team_id TEXT NOT NULL,
                reward_id TEXT NOT NULL, amount INTEGER NOT NULL, created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_records (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
                receipt_id TEXT, reward_id TEXT, attempt_id TEXT,
                team_id TEXT, instance_id TEXT, generation INTEGER,
                request_digest TEXT, principal TEXT, reason TEXT, created_at REAL NOT NULL
            );
        """)
        self.db.commit()
        self.current_generation = current_generation
        self.receipt_validator = receipt_validator
        self._lock = threading.RLock()

    def close(self):
        with self._lock:
            self.db.close()

    def settle(self, receipt: dict, *, idempotency_key: str, principal: str) -> dict:
        if principal != receipt.get("verifierId"):
            raise PermissionError("verifier principal required")
        if self.receipt_validator and not self.receipt_validator(receipt):
            raise PermissionError("invalid verifier receipt")
        if self.current_generation(receipt.get("instanceId")) != int(receipt.get("generation", 0)):
            raise PermissionError("stale generation")
        if receipt.get("decision") not in ("PASS", "FAIL", "PENDING"):
            raise ValueError("invalid receipt decision")
        request_digest = hashlib.sha256(
            json.dumps(receipt, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute("SELECT * FROM reward_operations WHERE idempotency_key=?",
                                  (idempotency_key,)).fetchone()
            if old:
                if old["request_digest"] != request_digest:
                    self.db.rollback()
                    raise ValueError("reward idempotency conflict")
                self.db.commit()
                return json.loads(old["result_json"])
            if self.current_generation(receipt.get("instanceId")) != int(receipt.get("generation", 0)):
                self._audit("REWARD_REJECTED", receipt, request_digest, principal, "stale_generation")
                self.db.rollback()
                raise PermissionError("stale generation")
            existing = self.db.execute("""SELECT * FROM reward_grants WHERE
                receipt_id=? OR (match_id=? AND team_id=? AND instance_id=? AND
                generation=? AND reward_slot=?)""", (receipt.get("receiptId"), receipt.get("matchId"),
                receipt.get("teamId"), receipt.get("instanceId"), int(receipt.get("generation", 0)),
                "instance_completion")).fetchone()
            reward_id = existing["reward_id"] if existing else None
            amount = 0
            event_type = "REWARD_SKIPPED"
            if receipt["decision"] == "PASS" and receipt.get("stageId") == "FINAL" and not existing:
                reward_id = "reward-" + secrets.token_hex(8)
                source_item_id = "item-" + secrets.token_hex(8)
                amount = 1
                self.db.execute("""INSERT INTO reward_grants VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (reward_id, receipt["receiptId"], receipt["matchId"], receipt["teamId"],
                     receipt["instanceId"], int(receipt["generation"]), "instance_completion", amount,
                     source_item_id, time.time()))
                self.db.execute("INSERT INTO inventory_entries VALUES (?, ?, ?, ?, ?)",
                    (source_item_id, receipt["teamId"], reward_id, amount, time.time()))
                event_type = "REWARD_GRANTED"
            result = {"decision": receipt["decision"], "rewardId": reward_id,
                      "amount": amount, "receiptId": receipt["receiptId"]}
            self.db.execute("INSERT INTO reward_operations VALUES (?, ?, ?, ?)",
                            (idempotency_key, request_digest, json.dumps(result), time.time()))
            self._audit(event_type, receipt, request_digest, principal,
                        "granted" if event_type == "REWARD_GRANTED" else receipt.get("decision", ""))
            self.db.commit()
            return result

    def _audit(self, event_type, receipt, request_digest, principal, reason):
        self.db.execute("""INSERT INTO audit_records
            (event_type, receipt_id, attempt_id, team_id, instance_id, generation,
             request_digest, principal, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (event_type, receipt.get("receiptId"),
            receipt.get("attemptId"), receipt.get("teamId"), receipt.get("instanceId"),
            receipt.get("generation"), request_digest, principal, reason, time.time()))

    def balance(self, team_id: str) -> int:
        with self._lock:
            row = self.db.execute("SELECT COALESCE(SUM(amount), 0) AS amount FROM inventory_entries WHERE team_id=?",
                                  (team_id,)).fetchone()
            return int(row["amount"])

    def audit(self, after_seq: int = 0) -> list[dict]:
        with self._lock:
            return [{"eventType": row["event_type"], **dict(row)} for row in self.db.execute(
                "SELECT * FROM audit_records WHERE seq>? ORDER BY seq", (after_seq,))]

    def export_audit(self, path: str | Path) -> int:
        rows = self.audit()
        target = Path(path)
        target.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                          encoding="utf-8")
        return len(rows)
