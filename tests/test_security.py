"""安全模块：签名、防重放与限流。"""
import time
import unittest

from engine import security


class TestSign(unittest.TestCase):
    def test_sign_deterministic_and_distinct(self):
        a = security.sign("sec", "POST", "/agent/action", "100", "n1")
        b = security.sign("sec", "POST", "/agent/action", "100", "n1")
        c = security.sign("sec", "POST", "/agent/action", "100", "n2")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertEqual(len(a), 64)

    def test_verify_signature_ok(self):
        sig = security.sign("sec", "POST", "/agent/action", "100", "n1")
        self.assertIsNone(security.verify_signature(
            "sec", "POST", "/agent/action", "100", "n1", sig, now=100.0))

    def test_verify_signature_bad(self):
        sig = security.sign("sec", "POST", "/agent/action", "100", "n1")
        self.assertIsNotNone(security.verify_signature(
            "sec", "POST", "/agent/action", "100", "n1", "0" * 64, now=100.0))
        # 篡改方法/路径应失败
        self.assertIsNotNone(security.verify_signature(
            "sec", "GET", "/agent/action", "100", "n1", sig, now=100.0))

    def test_verify_timestamp_window(self):
        sig = security.sign("sec", "POST", "/agent/action", "100", "n1")
        self.assertIsNotNone(security.verify_signature(
            "sec", "POST", "/agent/action", "100", "n1", sig, now=100.0 + 200))
        self.assertIsNotNone(security.verify_signature(
            "sec", "POST", "/agent/action", "bad", "n1", sig, now=100.0))


class TestNonce(unittest.TestCase):
    def test_nonce_single_use(self):
        cache = security.NonceCache()
        self.assertTrue(cache.accept("n1", now=1.0))
        self.assertFalse(cache.accept("n1", now=1.0))

    def test_nonce_expiry(self):
        cache = security.NonceCache(ttl=10.0)
        self.assertTrue(cache.accept("n1", now=1.0))
        self.assertFalse(cache.accept("n1", now=2.0))    # TTL 内拒绝复用
        self.assertTrue(cache.accept("n1", now=12.0))    # 过期释放（重放另由时间窗拦截）

    def test_nonce_cap(self):
        cache = security.NonceCache(cap=2)
        self.assertTrue(cache.accept("a", now=1.0))
        self.assertTrue(cache.accept("b", now=1.0))
        self.assertFalse(cache.accept("c", now=1.0))

    def test_verify_rejects_reused_nonce(self):
        cache = security.NonceCache()
        sig = security.sign("sec", "POST", "/x", "100", "n1")
        self.assertIsNone(security.verify_signature(
            "sec", "POST", "/x", "100", "n1", sig, nonces=cache, now=100.0))
        self.assertIsNotNone(security.verify_signature(
            "sec", "POST", "/x", "100", "n1", sig, nonces=cache, now=100.0))


class TestRateLimiter(unittest.TestCase):
    def test_allows_under_limit(self):
        rl = security.RateLimiter(3, 60.0)
        self.assertTrue(all(rl.allow("k", now=1.0) for _ in range(3)))

    def test_blocks_over_limit(self):
        rl = security.RateLimiter(2, 60.0)
        rl.allow("k", now=1.0)
        rl.allow("k", now=1.0)
        self.assertFalse(rl.allow("k", now=1.0))

    def test_window_slides(self):
        rl = security.RateLimiter(1, 60.0)
        self.assertTrue(rl.allow("k", now=1.0))
        self.assertFalse(rl.allow("k", now=2.0))
        self.assertTrue(rl.allow("k", now=62.0))


if __name__ == "__main__":
    unittest.main()
