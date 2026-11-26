from __future__ import annotations

import json
import os
import secrets
import time


class PostgresChallengeStore:
    """PostgreSQL backend; requires the optional `postgres` dependency."""

    def __init__(self, dsn: str | None = None):
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("install the postgres extra to use PostgreSQL") from exc
        self._psycopg = psycopg
        self.db = psycopg.connect(dsn or os.environ["DATABASE_URL"])
        self.db.autocommit = False
        with self.db.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS challenge_tasks (
                job_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL UNIQUE,
                idempotency_key TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
                payload_json JSONB NOT NULL, state TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, refunded DOUBLE PRECISION NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '', verifier_id TEXT NOT NULL DEFAULT '',
                refund_key TEXT UNIQUE, refund_digest TEXT, updated_at DOUBLE PRECISION NOT NULL,
                lease_owner TEXT, lease_token TEXT, lease_expires_at DOUBLE PRECISION,
                lease_version INTEGER NOT NULL DEFAULT 0
            )""")
            cur.execute("""CREATE TABLE IF NOT EXISTS refund_operations (
                refund_key TEXT PRIMARY KEY, job_id TEXT NOT NULL,
                request_digest TEXT NOT NULL, result_json JSONB NOT NULL,
                created_at DOUBLE PRECISION NOT NULL
            )""")
        self.db.commit()

    def close(self):
        self.db.close()

    def claim_next(self, worker_id: str, lease_seconds: float):
        with self.db.transaction():
            with self.db.cursor() as cur:
                cur.execute("""SELECT job_id, lease_version FROM challenge_tasks
                    WHERE state='QUEUED' OR (state='RUNNING' AND lease_expires_at <= %s)
                    ORDER BY updated_at, job_id FOR UPDATE SKIP LOCKED LIMIT 1""", (time.time(),))
                row = cur.fetchone()
                if not row:
                    return None
                token = secrets.token_urlsafe(18)
                cur.execute("""UPDATE challenge_tasks SET state='RUNNING', lease_owner=%s,
                    lease_token=%s, lease_expires_at=%s, lease_version=%s,
                    attempts=attempts+1, updated_at=%s WHERE job_id=%s""",
                    (worker_id, token, time.time() + lease_seconds, row[1] + 1,
                     time.time(), row[0]))
                return {"jobId": row[0], "leaseToken": token, "leaseOwner": worker_id}
