from __future__ import annotations

import hashlib
import json
import queue
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass
from pathlib import Path

from .challenge_store import ChallengeStore


class IdempotencyConflict(ValueError):
    pass


@dataclass
class ChallengeJob:
    job_id: str
    attempt_id: str
    key: str
    digest: str
    payload: dict
    state: str = "QUEUED"
    attempts: int = 0
    refunded: float = 0.0
    error: str = ""
    verifier_id: str = ""
    refund_key: str | None = None
    refund_digest: str | None = None


class ChallengeService:
    def __init__(self, execute, *, timeout: float = 30.0,
                 max_retries: int = 2, retry_delay: float = 0.25,
                 store_path: str | Path | None = None, autostart: bool = True):
        self.execute = execute
        self.timeout = max(0.001, float(timeout))
        self.max_retries = max(0, int(max_retries))
        self.retry_delay = max(0.0, float(retry_delay))
        self._jobs: dict[str, ChallengeJob] = {}
        self._keys: dict[str, ChallengeJob] = {}
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.RLock()
        self._seq = 0
        self._closed = False
        self.store = ChallengeStore(store_path) if store_path else None
        self._restore()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self.worker_id = f"worker-{threading.get_native_id()}-{secrets.token_hex(4)}"
        if autostart:
            self._worker.start()

    @staticmethod
    def _digest(payload: dict) -> str:
        raw = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def submit(self, attempt_id: str, idempotency_key: str, payload: dict) -> dict:
        if not attempt_id or not idempotency_key:
            raise ValueError("attempt and idempotency key required")
        digest = self._digest(payload)
        with self._lock:
            old = self._keys.get(idempotency_key)
            if not old and self.store:
                row = self.store.get_key(idempotency_key)
                if row:
                    old = self._from_row(row)
                    self._jobs[old.job_id] = old
                    self._keys[old.key] = old
            if old:
                if old.attempt_id != attempt_id or old.digest != digest:
                    raise IdempotencyConflict(idempotency_key)
                result = self._view(old)
                result["idempotent"] = True
                return result
            self._seq += 1
            job = ChallengeJob(f"job_{self._seq:06d}", attempt_id,
                               idempotency_key, digest, dict(payload or {}))
            self._jobs[job.job_id] = job
            self._keys[idempotency_key] = job
            if self.store:
                self.store.insert(job.__dict__)
            self._queue.put(job.job_id)
            return self._view(job)

    def poll(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(job_id)
            return self._view(job)

    def poll_attempt(self, attempt_id: str) -> dict | None:
        with self._lock:
            job = next((x for x in self._jobs.values()
                        if x.attempt_id == attempt_id), None)
            return self._view(job) if job else None

    def refund(self, job_id: str, reason: str, verifier_id: str,
               refund_key: str | None = None) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(job_id)
            refund_key = refund_key or f"legacy-refund:{job.attempt_id}"
            digest = self._digest({"jobId": job_id, "reason": reason or "platform_failure",
                                   "verifierId": verifier_id or "unknown"})
            if job.refund_key:
                if job.refund_key != refund_key or job.refund_digest != digest:
                    raise IdempotencyConflict(refund_key)
            if job.state == "REFUNDED":
                result = self._view(job)
                result["refunded"] = 0.0
                return result
            if job.state in ("PASS", "FAIL", "FAILED"):
                return self._view(job)
            job.state = "REFUNDED"
            job.refunded = 1.0
            job.error = reason or "platform_failure"
            job.verifier_id = verifier_id or "unknown"
            job.refund_key = refund_key
            job.refund_digest = digest
            if self.store:
                result = self.store.refund_atomically(
                    job.job_id, refund_key, digest, reason, verifier_id)
                job.state = result["state"]
                job.refunded = result.get("refunded", 0.0)
            return self._view(job)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        if self._worker.is_alive():
            self._queue.put(None)
            self._worker.join(timeout=1.0)
        if self.store:
            self.store.close()

    def _restore(self):
        if not self.store:
            return
        for row in self.store.load_all():
            job = self._from_row(row)
            self._jobs[job.job_id] = job
            self._keys[job.key] = job
            if job.state in ("QUEUED", "RUNNING"):
                job.state = "QUEUED"
                self._queue.put(job.job_id)

    @staticmethod
    def _from_row(row):
        return ChallengeJob(row["job_id"], row["attempt_id"], row["idempotency_key"],
                            row["request_digest"], json.loads(row["payload_json"]),
                            row["state"], row["attempts"], row["refunded"], row["error"],
                            row["verifier_id"], row.get("refund_key"), row.get("refund_digest"))

    def _run(self) -> None:
        while True:
            if self.store:
                if self._closed:
                    return
                claimed = self.store.claim_next(self.worker_id, max(1.0, self.timeout * 2))
                if not claimed:
                    time.sleep(0.02)
                    continue
                job_id = claimed["jobId"]
                lease_token = claimed["leaseToken"]
            else:
                job_id = self._queue.get()
                lease_token = None
            if job_id is None:
                return
            with self._lock:
                job = self._jobs.get(job_id)
                if not job or job.state == "REFUNDED":
                    continue
                job.state = "RUNNING"
                if self.store:
                    self.store.update(job)
            self._execute_with_retry(job, lease_token)

    def _execute_with_retry(self, job: ChallengeJob, lease_token: str | None = None) -> None:
        for attempt in range(self.max_retries + 1):
            with self._lock:
                if job.state == "REFUNDED":
                    return
                job.attempts = attempt + 1
            executor = ThreadPoolExecutor(max_workers=1)
            future = executor.submit(self.execute, job)
            try:
                result = future.result(timeout=self.timeout)
                status = str((result or {}).get("status", "FAIL")).upper()
                with self._lock:
                    if job.state != "REFUNDED":
                        job.state = "PASS" if status == "PASS" else "FAIL"
                        job.error = str((result or {}).get("error", ""))
                        if self.store and lease_token:
                            self.store.finish(job.job_id, lease_token, job.state)
                return
            except TimeoutError:
                future.cancel()
                error = "execution_timeout"
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
            with self._lock:
                if job.state == "REFUNDED":
                    return
                job.error = error
                if self.store and lease_token:
                    self.store.renew(job.job_id, lease_token, max(1.0, self.timeout * 2))
            if attempt < self.max_retries:
                time.sleep(self.retry_delay * (2 ** attempt))
        with self._lock:
            if job.state != "REFUNDED":
                job.state = "FAILED"
                if self.store and lease_token:
                    self.store.finish(job.job_id, lease_token, job.state)

    @staticmethod
    def _view(job: ChallengeJob) -> dict:
        return {"jobId": job.job_id, "attemptId": job.attempt_id,
                "state": job.state, "attempts": job.attempts,
                "refunded": job.refunded, "error": job.error}
