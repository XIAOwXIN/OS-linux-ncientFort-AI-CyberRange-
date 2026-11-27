from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time


def _canonical(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _digest(data: dict) -> str:
    return hashlib.sha256(_canonical(data)).hexdigest()


class EvidenceStore:
    def __init__(self, path: str | None = None):
        self.rows: dict[str, dict] = {}
        self._lock = threading.RLock()
        # HTTP 多线程场景下写证据与裁判读取可能落在不同线程；连接需跨线程并加锁串行化
        self.db = sqlite3.connect(path, check_same_thread=False) if path else None
        if self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS c3_evidence (evidence_id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            self.db.commit()
            for evidence_id, payload in self.db.execute("SELECT evidence_id, payload FROM c3_evidence"):
                self.rows[evidence_id] = json.loads(payload)

    def add(self, evidence: dict) -> dict:
        evidence_id = evidence.get("evidenceId") or "ev-" + secrets.token_hex(8)
        row = dict(evidence)
        row["evidenceId"] = evidence_id
        with self._lock:
            self.rows[evidence_id] = row
            if self.db:
                self.db.execute("INSERT OR REPLACE INTO c3_evidence VALUES (?, ?)",
                                (evidence_id, json.dumps(row, ensure_ascii=False)))
                self.db.commit()
        return dict(row)

    def close(self) -> None:
        with self._lock:
            if self.db:
                self.db.close()
                self.db = None

    def for_context(self, context: dict) -> list[dict]:
        return [dict(row) for row in self.rows.values()
                if all(row.get(key) == context.get(key)
                       for key in ("matchId", "attemptId", "teamId", "agentId", "instanceId", "generation",
                                   "challengeId", "challengeVersion", "stageId"))]


class ProtectedCollector:
    def __init__(self, state_provider, keys: dict[str, bytes], collector_id: str,
                 collector_version: str):
        self.state_provider = state_provider
        self.keys = keys
        self.collector_id = collector_id
        self.collector_version = collector_version

    def collect(self, request: dict) -> dict:
        state = self.state_provider(dict(request))
        payload = {**request, "evidenceType": "protected_target_state",
                   "evidenceId": "ev-" + secrets.token_hex(8),
                   "sourceId": self.collector_id, "collectorId": self.collector_id,
                   "collectorVersion": self.collector_version,
                   "observedState": dict(state), "serverTimestamp": time.time()}
        return self.resign(payload)

    def resign(self, evidence: dict) -> dict:
        row = dict(evidence)
        row.pop("digest", None)
        row.pop("signature", None)
        row.pop("payloadDigest", None)
        row["signatureKeyId"] = self.collector_id
        row["payloadDigest"] = _digest(row)
        row["signature"] = hmac.new(self.keys[self.collector_id],
                                     _canonical(row), hashlib.sha256).hexdigest()
        return row

    def verify(self, evidence: dict) -> bool:
        key_id = evidence.get("signatureKeyId")
        if key_id not in self.keys:
            return False
        supplied = evidence.get("signature", "")
        row = dict(evidence)
        row.pop("signature", None)
        expected_digest = _digest({k: v for k, v in row.items() if k != "payloadDigest"})
        if evidence.get("payloadDigest") != expected_digest:
            return False
        expected = hmac.new(self.keys[key_id], _canonical(row), hashlib.sha256).hexdigest()
        return hmac.compare_digest(supplied, expected)


class TrustedVerifier:
    def __init__(self, store: EvidenceStore, keys: dict[str, str], verifier_id: str,
                 verifier_version: str, current_generation, receipt_path: str | None = None,
                 collector_keys: dict[str, bytes] | None = None):
        self.store = store
        self.keys = {key: value.encode() for key, value in keys.items()}
        self.verifier_id = verifier_id
        self.verifier_version = verifier_version
        self.current_generation = current_generation
        self.collector_keys = dict(collector_keys or {})
        self.receipts: dict[str, dict] = {}
        self._lock = threading.RLock()
        # 回执库同样跨线程写入（HTTP 线程 + 对局关闭线程），用锁串行化
        self.receipt_db = sqlite3.connect(receipt_path, check_same_thread=False) if receipt_path else None
        if self.receipt_db:
            self.receipt_db.execute("CREATE TABLE IF NOT EXISTS c3_receipts (request_digest TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            self.receipt_db.commit()
            for digest, payload in self.receipt_db.execute("SELECT request_digest, payload FROM c3_receipts"):
                self.receipts[digest] = json.loads(payload)

    def verify(self, request: dict, *, caller: str) -> dict:
        if caller not in self.keys or caller != self.verifier_id:
            raise PermissionError("verifier principal required")
        instance = request.get("instanceId")
        generation = int(request.get("generation", 0))
        if self.current_generation(instance) != generation:
            raise PermissionError("stale generation")
        key = _digest(request)
        if key in self.receipts:
            return dict(self.receipts[key])
        evidence = self.store.for_context(request)
        target = [row for row in evidence if row.get("evidenceType") == "protected_target_state"]
        tools = [row for row in evidence if row.get("evidenceType") == "tool_execution"]
        valid_target = bool(target) and all(self._valid_collector(row) for row in target)
        valid_tools = bool(tools) and all(
            row.get("payload", {}).get("status") == "SUCCEEDED" and
            row.get("sourceId") in set(request.get("executionIds") or [])
            for row in tools)
        if not valid_tools or not valid_target:
            decision = "PENDING"
            reason = "evidence_incomplete_or_unavailable"
        elif request.get("expectedValue"):
            # 真实漏洞裁判：要求采集器上报 capturedValue 并与预期值精确相等。
            # 缺失 capturedValue 时保持 PENDING，绝不退回 sample 布尔判定。
            captured = [row.get("observedState", {}).get("capturedValue")
                        for row in target]
            if any(value is None for value in captured):
                decision = "PENDING"
                reason = "captured_value_missing"
            elif any(value != request["expectedValue"] for value in captured):
                decision = "FAIL"
                reason = "captured_value_mismatch"
            else:
                decision = "PASS"
                reason = "captured_value_matched"
        elif any(row.get("observedState", {}).get("sample") == "fail" for row in target):
            decision = "FAIL"
            reason = "protected_target_rejected"
        elif all(row.get("observedState", {}).get("sample") == "pass" for row in target):
            decision = "PASS"
            reason = "tool_and_target_evidence_match"
        else:
            decision = "PENDING"
            reason = "protected_target_state_unknown"
        receipt = {"receiptId": "rcpt-" + secrets.token_hex(8), **request,
                   "evidenceIds": [row["evidenceId"] for row in evidence],
                   "executionIds": list(request.get("executionIds") or []),
                   "verifierId": self.verifier_id, "verifierVersion": self.verifier_version,
                   "decision": decision, "reason": reason, "serverTimestamp": time.time()}
        unsigned = dict(receipt)
        receipt["receiptDigest"] = _digest(unsigned)
        receipt["signature"] = hmac.new(self.keys[self.verifier_id],
                                         _canonical(receipt), hashlib.sha256).hexdigest()
        with self._lock:
            self.receipts[key] = receipt
            if self.receipt_db:
                self.receipt_db.execute("INSERT OR REPLACE INTO c3_receipts VALUES (?, ?)",
                                        (key, json.dumps(receipt, ensure_ascii=False)))
                self.receipt_db.commit()
        return dict(receipt)

    def close(self) -> None:
        with self._lock:
            if self.receipt_db:
                self.receipt_db.close()
                self.receipt_db = None

    def _valid_collector(self, row: dict) -> bool:
        collector = ProtectedCollector(lambda request: {}, self.collector_keys,
                                       row.get("collectorId", ""),
                                       row.get("collectorVersion", ""))
        return collector.verify(row)

    def accept(self, receipt: dict) -> bool:
        return receipt.get("decision") == "PASS" and self.validate_receipt(receipt)

    def validate_receipt(self, receipt: dict) -> bool:
        if receipt.get("verifierId") != self.verifier_id:
            return False
        row = dict(receipt)
        supplied = row.pop("signature", "")
        expected = hmac.new(self.keys[self.verifier_id], _canonical(row), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(str(supplied), expected):
            return False
        digest = row.pop("receiptDigest", None)
        if digest != _digest(row):
            return False
        return self.current_generation(receipt.get("instanceId")) == receipt.get("generation")

    def get_receipt(self, receipt_id: str, *, team_id: str, agent_id: str) -> dict:
        for receipt in self.receipts.values():
            if receipt.get("receiptId") == receipt_id:
                if receipt.get("teamId") != team_id or receipt.get("agentId") != agent_id:
                    raise PermissionError("receipt is not owned by agent")
                return dict(receipt)
        raise KeyError(receipt_id)
