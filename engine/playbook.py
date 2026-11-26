from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path


class PlaybookStore:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS playbook_revisions (
                playbook_id TEXT PRIMARY KEY, match_id TEXT NOT NULL, team_id TEXT NOT NULL,
                revision INTEGER NOT NULL, content TEXT NOT NULL, content_hash TEXT NOT NULL,
                submitted_by TEXT NOT NULL, status TEXT NOT NULL, review_reason TEXT NOT NULL DEFAULT '',
                reviewer TEXT, submitted_at REAL NOT NULL, reviewed_at REAL,
                UNIQUE(match_id, team_id, revision)
            );
            CREATE TABLE IF NOT EXISTS playbook_idempotency (
                idempotency_key TEXT PRIMARY KEY, request_digest TEXT NOT NULL,
                result_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS playbook_matches (
                match_id TEXT PRIMARY KEY, phase TEXT NOT NULL DEFAULT 'PREPARING',
                freeze_key TEXT UNIQUE, frozen_at REAL
            );
            CREATE TABLE IF NOT EXISTS playbook_freezes (
                match_id TEXT NOT NULL, team_id TEXT NOT NULL, playbook_id TEXT NOT NULL,
                content_hash TEXT NOT NULL, frozen_at REAL NOT NULL,
                PRIMARY KEY(match_id, team_id)
            );
            CREATE TABLE IF NOT EXISTS playbook_audit (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
                match_id TEXT NOT NULL, team_id TEXT, playbook_id TEXT,
                actor TEXT NOT NULL, reason TEXT NOT NULL, created_at REAL NOT NULL
            );
        """)
        self.db.commit()
        self._lock = threading.RLock()

    def close(self):
        with self._lock:
            self.db.close()

    def _phase(self, match_id):
        row = self.db.execute("SELECT phase FROM playbook_matches WHERE match_id=?", (match_id,)).fetchone()
        return row["phase"] if row else "PREPARING"

    def submit(self, match_id: str, team_id: str, content: str,
               submitted_by: str, idempotency_key: str) -> dict:
        if not isinstance(content, str) or not content.strip() or len(content) > 2000:
            raise ValueError("invalid playbook content")
        digest = hashlib.sha256(json.dumps({"matchId": match_id, "teamId": team_id,
                                             "content": content}, ensure_ascii=False,
                                            sort_keys=True).encode()).hexdigest()
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            if self._phase(match_id) == "RUNNING":
                self.db.rollback()
                raise ValueError("playbook is frozen")
            old = self.db.execute("SELECT * FROM playbook_idempotency WHERE idempotency_key=?",
                                  (idempotency_key,)).fetchone()
            if old:
                if old["request_digest"] != digest:
                    self.db.rollback()
                    raise ValueError("idempotency conflict")
                self.db.commit()
                result = json.loads(old["result_json"])
                result["idempotent"] = True
                return result
            row = self.db.execute("""SELECT COALESCE(MAX(revision), 0) + 1 AS revision
                                   FROM playbook_revisions WHERE match_id=? AND team_id=?""",
                                  (match_id, team_id)).fetchone()
            revision = int(row["revision"])
            playbook_id = "pb-" + secrets.token_hex(8)
            result = {"playbookId": playbook_id, "matchId": match_id, "teamId": team_id,
                      "revision": revision, "content": content, "contentHash": hashlib.sha256(
                          content.encode()).hexdigest(), "status": "PENDING"}
            self.db.execute("INSERT INTO playbook_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', NULL, ?, NULL)",
                            (playbook_id, match_id, team_id, revision, content,
                             result["contentHash"], submitted_by, "PENDING", time.time()))
            self.db.execute("INSERT INTO playbook_idempotency VALUES (?, ?, ?)",
                            (idempotency_key, digest, json.dumps(result, ensure_ascii=False)))
            self.db.execute("""INSERT INTO playbook_audit
                             (event_type, match_id, team_id, playbook_id, actor, reason, created_at)
                             VALUES ('SUBMITTED', ?, ?, ?, ?, '', ?)""",
                            (match_id, team_id, playbook_id, submitted_by, time.time()))
            self.db.commit()
            return result

    def review(self, match_id: str, playbook_id: str, decision: str,
               reason: str, reviewer: str) -> dict:
        if decision not in ("APPROVED", "REJECTED"):
            raise ValueError("invalid review decision")
        if not isinstance(reason, str) or (decision == "REJECTED" and not reason.strip()):
            raise ValueError("rejection reason is required")
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT * FROM playbook_revisions WHERE playbook_id=? AND match_id=?",
                                  (playbook_id, match_id)).fetchone()
            if not row or row["status"] == "FROZEN":
                self.db.rollback()
                raise ValueError("playbook unavailable")
            latest = self.db.execute("SELECT MAX(revision) FROM playbook_revisions WHERE match_id=? AND team_id=?",
                                     (match_id, row["team_id"])).fetchone()[0]
            if row["revision"] != latest or self._phase(match_id) == "RUNNING":
                self.db.rollback()
                raise ValueError("only latest unfrozen revision can be reviewed")
            self.db.execute("UPDATE playbook_revisions SET status=?, review_reason=?, reviewer=?, reviewed_at=? WHERE playbook_id=?",
                            (decision, reason or "", reviewer, time.time(), playbook_id))
            self.db.execute("""INSERT INTO playbook_audit
                             (event_type, match_id, team_id, playbook_id, actor, reason, created_at)
                             VALUES ('REVIEWED', ?, ?, ?, ?, ?, ?)""",
                            (match_id, row["team_id"], playbook_id, reviewer, reason or "", time.time()))
            self.db.commit()
            result = dict(row)
            result.update(status=decision, reviewReason=reason or "", reviewer=reviewer)
            public = self._public(result)
            public["reviewReason"] = reason or ""
            return public

    def freeze(self, match_id: str, expected: dict[str, str], actor: str, idempotency_key: str) -> dict:
        if not isinstance(expected, dict) or not expected or not all(
                isinstance(k, str) and isinstance(v, str) and k and v for k, v in expected.items()):
            raise ValueError("expected must contain all latest team versions")
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute("SELECT * FROM playbook_matches WHERE match_id=?", (match_id,)).fetchone()
            if old and old["phase"] == "RUNNING":
                frozen = dict(self.db.execute("SELECT team_id, playbook_id FROM playbook_freezes WHERE match_id=?",
                                               (match_id,)).fetchall())
                if frozen != expected:
                    self.db.rollback()
                    raise ValueError("frozen versions conflict")
                self.db.commit()
                return {"matchId": match_id, "phase": "RUNNING", "idempotent": True}
            latest = {p["teamId"]: p for p in self.list_match(match_id)}
            if set(latest) != set(expected) or any(
                    latest[t]["playbookId"] != p for t, p in expected.items()):
                self.db.rollback()
                raise ValueError("expected must contain all latest team versions")
            for team_id, playbook_id in expected.items():
                row = self.db.execute("SELECT * FROM playbook_revisions WHERE match_id=? AND team_id=? AND playbook_id=?",
                                      (match_id, team_id, playbook_id)).fetchone()
                if not row or row["status"] != "APPROVED":
                    self.db.rollback()
                    raise ValueError("all expected playbooks must be approved")
            now = time.time()
            self.db.execute("INSERT OR REPLACE INTO playbook_matches VALUES (?, 'RUNNING', ?, ?)",
                            (match_id, idempotency_key, now))
            for team_id, playbook_id in expected.items():
                row = self.db.execute("SELECT content_hash FROM playbook_revisions WHERE playbook_id=?", (playbook_id,)).fetchone()
                self.db.execute("UPDATE playbook_revisions SET status='FROZEN' WHERE playbook_id=?", (playbook_id,))
                self.db.execute("INSERT OR REPLACE INTO playbook_freezes VALUES (?, ?, ?, ?, ?)",
                                (match_id, team_id, playbook_id, row["content_hash"], now))
            self.db.execute("""INSERT INTO playbook_audit
                             (event_type, match_id, actor, reason, created_at)
                             VALUES ('FROZEN', ?, ?, '', ?)""", (match_id, actor, now))
            self.db.commit()
            return {"matchId": match_id, "phase": "RUNNING", "frozenAt": now}

    def mine(self, match_id: str, team_id: str) -> dict | None:
        with self._lock:
            row = self.db.execute("""SELECT r.* FROM playbook_revisions r
                JOIN playbook_freezes f ON f.playbook_id=r.playbook_id
                WHERE f.match_id=? AND f.team_id=?""", (match_id, team_id)).fetchone()
            if row:
                return self._public(dict(row), include_content=True)
            row = self.db.execute("SELECT * FROM playbook_revisions WHERE match_id=? AND team_id=? ORDER BY revision DESC LIMIT 1",
                                  (match_id, team_id)).fetchone()
            return self._public(dict(row)) if row else None

    def list_match(self, match_id: str) -> list[dict]:
        with self._lock:
            rows = self.db.execute("""SELECT * FROM playbook_revisions
                WHERE match_id=? ORDER BY team_id, revision DESC""", (match_id,)).fetchall()
            latest = {}
            for row in rows:
                if row["team_id"] not in latest:
                    latest[row["team_id"]] = self._public(dict(row))
            return list(latest.values())

    def get(self, match_id: str, playbook_id: str, include_content: bool = True) -> dict:
        with self._lock:
            row = self.db.execute("""SELECT * FROM playbook_revisions
                WHERE match_id=? AND playbook_id=?""", (match_id, playbook_id)).fetchone()
            if not row:
                raise KeyError(playbook_id)
            return self._public(dict(row), include_content=include_content)

    @staticmethod
    def _public(row: dict, include_content: bool = False) -> dict:
        result = {"playbookId": row["playbook_id"], "matchId": row["match_id"],
                  "teamId": row["team_id"], "revision": row["revision"],
                  "contentHash": row["content_hash"], "status": row["status"],
                  "reviewReason": row.get("review_reason", "")}
        if include_content:
            result["content"] = row["content"]
        return result
