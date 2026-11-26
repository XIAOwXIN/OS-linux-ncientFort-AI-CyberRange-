from __future__ import annotations

import json
import sqlite3
import threading
import secrets
import time
from pathlib import Path


class ChallengeStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS challenge_tasks (
            job_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL UNIQUE,
            idempotency_key TEXT NOT NULL, request_digest TEXT NOT NULL,
            payload_json TEXT NOT NULL, state TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, refunded REAL NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '', verifier_id TEXT NOT NULL DEFAULT '',
            refund_key TEXT, refund_digest TEXT, updated_at REAL NOT NULL,
            lease_owner TEXT, lease_token TEXT, lease_expires_at REAL,
            lease_version INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS challenge_key
        ON challenge_tasks(idempotency_key);
        CREATE UNIQUE INDEX IF NOT EXISTS refund_key
        ON challenge_tasks(refund_key) WHERE refund_key IS NOT NULL;
        CREATE TABLE IF NOT EXISTS refund_operations (
            refund_key TEXT PRIMARY KEY, job_id TEXT NOT NULL,
            request_digest TEXT NOT NULL, result_json TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS challenge_instances (
            instance_id TEXT PRIMARY KEY, team_id TEXT NOT NULL DEFAULT '',
            point_id TEXT NOT NULL DEFAULT '', challenge_id TEXT NOT NULL DEFAULT '',
            generation INTEGER NOT NULL DEFAULT 1, updated_at REAL NOT NULL
        );
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(challenge_tasks)")}
        for name, definition in {
            "lease_owner": "TEXT",
            "lease_token": "TEXT",
            "lease_expires_at": "REAL",
            "lease_version": "INTEGER NOT NULL DEFAULT 0",
            "challenge_id": "TEXT NOT NULL DEFAULT ''",
            "challenge_version": "TEXT NOT NULL DEFAULT ''",
            "instance_id": "TEXT NOT NULL DEFAULT ''",
            "generation": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            if name not in columns:
                self.db.execute(f"ALTER TABLE challenge_tasks ADD COLUMN {name} {definition}")
        self.db.commit()

    def register_instance(self, instance_id: str, team_id: str, point_id: str,
                          challenge_id: str, generation: int = 1) -> None:
        """登记实例代次；重复登记不覆盖已有代次。"""
        with self._lock:
            self.db.execute("""INSERT OR IGNORE INTO challenge_instances
                (instance_id, team_id, point_id, challenge_id, generation, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (instance_id, team_id, point_id, challenge_id, int(generation), time.time()))
            self.db.commit()

    def instance_generation(self, instance_id: str) -> int | None:
        with self._lock:
            row = self.db.execute(
                "SELECT generation FROM challenge_instances WHERE instance_id=?",
                (instance_id,)).fetchone()
            return int(row["generation"]) if row else None

    def rotate_generation(self, instance_id: str) -> int:
        """代次递增并撤销该实例未完成的尝试；已结算历史保留。"""
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT generation FROM challenge_instances WHERE instance_id=?",
                (instance_id,)).fetchone()
            generation = (int(row["generation"]) if row else 0) + 1
            if row:
                self.db.execute("""UPDATE challenge_instances SET generation=?, updated_at=?
                    WHERE instance_id=?""", (generation, time.time(), instance_id))
            else:
                self.db.execute("""INSERT INTO challenge_instances
                    (instance_id, generation, updated_at) VALUES (?, ?, ?)""",
                    (instance_id, generation, time.time()))
            self.db.execute("""UPDATE challenge_tasks SET state='REVOKED',
                error='generation_rotated', lease_owner=NULL, lease_token=NULL,
                lease_expires_at=NULL, updated_at=?
                WHERE instance_id=? AND state IN ('QUEUED', 'RUNNING', 'RESERVED')""",
                (time.time(), instance_id))
            self.db.commit()
            return generation

    def binding_valid(self, job_id: str, instance_id: str, generation: int) -> bool:
        """校验任务仍绑定该实例的当前代次，旧代次与跨实例一律拒绝。"""
        with self._lock:
            row = self.db.execute("""SELECT instance_id, generation FROM challenge_tasks
                WHERE job_id=?""", (job_id,)).fetchone()
            if not row or row["instance_id"] != instance_id:
                return False
            if int(row["generation"]) != int(generation):
                return False
            current = self.db.execute(
                "SELECT generation FROM challenge_instances WHERE instance_id=?",
                (instance_id,)).fetchone()
            return bool(current) and int(current["generation"]) == int(generation)

    def bind_task(self, job_id: str, challenge_id: str, challenge_version: str,
                  instance_id: str, generation: int) -> bool:
        with self._lock:
            current = self.db.execute(
                "SELECT generation FROM challenge_instances WHERE instance_id=?",
                (instance_id,)).fetchone()
            if current is None:
                self.db.execute("""INSERT INTO challenge_instances
                    (instance_id, challenge_id, generation, updated_at)
                    VALUES (?, ?, ?, ?)""",
                    (instance_id, challenge_id, int(generation), time.time()))
            elif int(current["generation"]) != int(generation):
                return False
            cur = self.db.execute("""UPDATE challenge_tasks SET challenge_id=?,
                challenge_version=?, instance_id=?, generation=?, updated_at=?
                WHERE job_id=?""",
                (challenge_id, challenge_version, instance_id, int(generation),
                 time.time(), job_id))
            self.db.commit()
            return cur.rowcount == 1

    def close(self):
        with self._lock:
            self.db.close()

    def load_all(self):
        with self._lock:
            return [dict(row) for row in self.db.execute("SELECT * FROM challenge_tasks")]

    def get(self, job_id):
        with self._lock:
            row = self.db.execute("SELECT * FROM challenge_tasks WHERE job_id=?", (job_id,)).fetchone()
            return dict(row) if row else None

    def get_attempt(self, attempt_id):
        with self._lock:
            row = self.db.execute("SELECT * FROM challenge_tasks WHERE attempt_id=?", (attempt_id,)).fetchone()
            return dict(row) if row else None

    def get_key(self, key):
        with self._lock:
            row = self.db.execute("SELECT * FROM challenge_tasks WHERE idempotency_key=?", (key,)).fetchone()
            return dict(row) if row else None

    def insert(self, row):
        with self._lock:
            self.db.execute("""INSERT INTO challenge_tasks
                (job_id, attempt_id, idempotency_key, request_digest, payload_json,
                 state, attempts, refunded, error, verifier_id, updated_at,
                 challenge_id, challenge_version, instance_id, generation)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, '', '', ?, ?, ?, ?, ?)""",
                (row["job_id"], row["attempt_id"], row["key"], row["digest"],
                 json.dumps(row["payload"], ensure_ascii=False, sort_keys=True), row["state"],
                 time.time(), str(row.get("challengeId") or row.get("challenge_id") or ""),
                 str(row.get("challengeVersion") or row.get("challenge_version") or ""),
                 str(row.get("instanceId") or row.get("instance_id") or ""),
                 int(row.get("generation") or 0)))
            instance_id = str(row.get("instanceId") or row.get("instance_id") or "")
            if instance_id:
                self.db.execute("""INSERT OR IGNORE INTO challenge_instances
                    (instance_id, team_id, point_id, challenge_id, generation, updated_at)
                    VALUES (?, '', '', ?, ?, ?)""",
                    (instance_id, str(row.get("challengeId") or row.get("challenge_id") or ""),
                     int(row.get("generation") or 1), time.time()))
            self.db.commit()

    def claim_next(self, worker_id: str, lease_seconds: float) -> dict | None:
        with self._lock:
            now = time.time()
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("""SELECT * FROM challenge_tasks
                WHERE state='QUEUED' OR (state='RUNNING' AND lease_expires_at <= ?)
                ORDER BY updated_at, job_id LIMIT 1""", (now,)).fetchone()
            if not row:
                self.db.commit()
                return None
            token = secrets.token_urlsafe(18)
            version = int(row["lease_version"]) + 1
            self.db.execute("""UPDATE challenge_tasks SET state='RUNNING',
                lease_owner=?, lease_token=?, lease_expires_at=?, lease_version=?,
                attempts=attempts+1, updated_at=? WHERE job_id=?""",
                (worker_id, token, now + max(0.001, lease_seconds), version, now,
                 row["job_id"]))
            self.db.commit()
            return {"jobId": row["job_id"], "leaseToken": token,
                    "leaseOwner": worker_id, "leaseVersion": version}

    def renew(self, job_id: str, lease_token: str, lease_seconds: float) -> bool:
        with self._lock:
            cur = self.db.execute("""UPDATE challenge_tasks SET lease_expires_at=?, updated_at=?
                WHERE job_id=? AND state='RUNNING' AND lease_token=?""",
                (time.time() + max(0.001, lease_seconds), time.time(), job_id, lease_token))
            self.db.commit()
            return cur.rowcount == 1

    def finish(self, job_id: str, lease_token: str, state: str) -> bool:
        with self._lock:
            cur = self.db.execute("""UPDATE challenge_tasks SET state=?, lease_owner=NULL,
                lease_token=NULL, lease_expires_at=NULL, updated_at=?
                WHERE job_id=? AND state='RUNNING' AND lease_token=?""",
                (state, time.time(), job_id, lease_token))
            self.db.commit()
            return cur.rowcount == 1

    def update(self, job):
        with self._lock:
            self.db.execute("""UPDATE challenge_tasks SET state=?, attempts=?, refunded=?,
                error=?, verifier_id=?, refund_key=?, refund_digest=?, updated_at=strftime('%s','now')
                WHERE job_id=?""", (job.state, job.attempts, job.refunded, job.error,
                job.verifier_id, job.refund_key, job.refund_digest, job.job_id))
            self.db.commit()

    def refund_atomically(self, job_id: str, refund_key: str,
                          digest: str, reason: str, verifier_id: str) -> dict:
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            operation = self.db.execute(
                "SELECT * FROM refund_operations WHERE refund_key=?", (refund_key,)
            ).fetchone()
            if operation:
                if operation["request_digest"] != digest:
                    self.db.rollback()
                    raise ValueError("refund key conflict")
                self.db.commit()
                return json.loads(operation["result_json"])
            row = self.db.execute(
                "SELECT * FROM challenge_tasks WHERE job_id=?", (job_id,)
            ).fetchone()
            if not row:
                self.db.rollback()
                raise KeyError(job_id)
            if row["state"] == "REFUNDED":
                result = {"state": "REFUNDED", "refunded": 0.0}
            elif row["state"] in ("PASS", "FAIL", "FAILED"):
                result = {"state": row["state"], "refunded": 0.0}
            else:
                result = {"state": "REFUNDED", "refunded": 1.0}
                self.db.execute("""UPDATE challenge_tasks SET state='REFUNDED',
                    refunded=1.0, error=?, verifier_id=?, refund_key=?, refund_digest=?,
                    lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL,
                    updated_at=? WHERE job_id=?""",
                    (reason or "platform_failure", verifier_id or "unknown",
                     refund_key, digest, time.time(), job_id))
            self.db.execute("""INSERT INTO refund_operations
                (refund_key, job_id, request_digest, result_json, created_at)
                VALUES (?, ?, ?, ?, ?)""",
                (refund_key, job_id, digest, json.dumps(result), time.time()))
            self.db.commit()
            return result
