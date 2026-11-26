"""请求鉴权、签名与限流：Agent 接入与管理接口的统一门禁。

签名算法与 Agent 任务书一致：
    HMAC-SHA256(api_secret, METHOD + "\\n" + PATH + "\\n" + TS + "\\n" + NONCE)
签名只覆盖 path（不含 query），body 不参与签名。
"""
from __future__ import annotations

import hmac
import hashlib
import secrets
import threading
import time

SIGN_WINDOW = 120.0     # 签名时间窗（秒）
NONCE_TTL = 300.0       # nonce 有效期（秒）
NONCE_MAX = 8192        # nonce 缓存上限，超出即拒绝（防内存膨胀）


def sign(secret: str, method: str, path: str, ts: str, nonce: str) -> str:
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(24)


def new_secret() -> str:
    return secrets.token_hex(16)


class NonceCache:
    """防重放：同一 nonce 在 TTL 内不可复用。"""

    def __init__(self, ttl: float = NONCE_TTL, cap: int = NONCE_MAX):
        self.ttl = ttl
        self.cap = cap
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def accept(self, nonce: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if not nonce:
            return False
        with self._lock:
            expired = [k for k, exp in self._seen.items() if exp <= now]
            for k in expired:
                del self._seen[k]
            if nonce in self._seen:
                return False
            if len(self._seen) >= self.cap:
                return False
            self._seen[nonce] = now + self.ttl
            return True


class RateLimiter:
    """滑动窗口限流：key 在窗口内最多允许 limit 次。"""

    def __init__(self, limit: int, window: float = 60.0):
        self.limit = max(1, int(limit))
        self.window = float(window)
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            hits = self._hits.setdefault(key, [])
            cutoff = now - self.window
            hits[:] = [t for t in hits if t > cutoff]
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True


def verify_signature(secret: str, method: str, path: str, ts: str, nonce: str,
                     sig: str, *, nonces: NonceCache | None = None,
                     now: float | None = None) -> str | None:
    """校验签名；返回错误描述，None 表示通过。"""
    now = time.time() if now is None else now
    try:
        ts_f = float(ts)
    except (TypeError, ValueError):
        return "bad timestamp"
    if abs(now - ts_f) > SIGN_WINDOW:
        return "timestamp out of window"
    if nonces is not None and not nonces.accept(nonce, now):
        return "nonce reused or expired"
    if not hmac.compare_digest(sign(secret, method, path, ts, nonce), sig or ""):
        return "bad signature"
    return None
