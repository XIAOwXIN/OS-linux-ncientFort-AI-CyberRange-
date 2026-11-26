"""挑战目录绑定与 generation 轮换的 HTTP 契约测试。"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from engine import webapp
from engine.agent import attestation_answer


CATALOG = {
    "challengeVersion": "cv-api-01",
    "challenges": [
        {"challengeId": "c-1s-web", "star": 1, "stages": ["S01"]},
        {"challengeId": "c-2s-pair", "star": 2, "stages": ["S01", "S02"]},
    ],
}


def _sign(secret: str, method: str, path: str, ts: str, nonce: str) -> str:
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


class TestChallengeBindingAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        webapp.RUNS = Path(self.tmp.name)
        webapp.CURRENT["run"] = None
        webapp.AGENT_MATCH["match"] = None
        webapp.AGENT_REGISTRY = webapp.AgentRegistry()
        self._limiters = (webapp.RATE_REGISTER, webapp.RATE_AGENT, webapp.RATE_START)
        webapp.RATE_REGISTER = webapp.RateLimiter(10, 3600.0)
        webapp.RATE_AGENT = webapp.RateLimiter(600, 60.0)
        webapp.RATE_START = webapp.RateLimiter(6, 60.0)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        m = webapp.AGENT_MATCH.get("match")
        if m:
            m.close()
        webapp.RUNS = self._runs
        webapp.AGENT_MATCH["match"] = None
        webapp.RATE_REGISTER, webapp.RATE_AGENT, webapp.RATE_START = self._limiters
        self.tmp.cleanup()

    def _req(self, method, path, body=None, headers=None, ok=True):
        data = json.dumps(body or {}).encode("utf-8")
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode("utf-8") or "{}")
            finally:
                e.close()
            if ok:
                raise
            return e.code, payload

    def _signed(self, path, cred, body=None):
        ts = str(int(time.time()))
        nonce = secrets.token_hex(16)
        return self._req("POST", path, body, {
            "Authorization": f"Bearer {cred['api_token']}",
            "X-Trace-Id": cred["trace_id"],
            "X-Agent-Timestamp": ts,
            "X-Agent-Nonce": nonce,
            "X-Agent-Signature": _sign(cred["api_secret"], "POST", path, ts, nonce),
        })

    def _admin(self, path, body, ok=True):
        return self._req("POST", path, body, ok=ok)

    def _scout(self):
        _, cred = self._req("POST", "/agent/register", {
            "model_group": "deepseek", "model_name": "deepseek-chat",
            "model_url": "https://api.deepseek.com/v1", "player_name": "绑定甲",
        }, {"X-Device-Id": "binding-device"})
        _, ch = self._signed("/agent/model/challenge", cred, {})
        self._signed("/agent/model/verify", cred,
                     {"nonce": ch["nonce"], "answer": attestation_answer(ch["nonce"])})
        _, started = self._admin("/api/agent-match/start",
                                 {"seed": 7, "teams": 2, "catalog": CATALOG})
        self.assertTrue(started.get("state"))
        _, claim = self._signed("/agent/claim", cred, {"role": "all"})
        self.assertTrue(claim["ok"])
        m = webapp.AGENT_MATCH["match"]
        team = m.st.teams[claim["teamId"]]
        point = next(p for p in m.st.points.values() if p.star == 2)
        point.owner = team.id
        team.ever_owned = True
        return cred, m, team, team.agents["scout"]

    def _reserve(self, cred, key):
        return self._signed("/agent/challenge/reserve", cred, {
            "skill": "recon_area", "params": {"roleContext": "scout"}, "idempotencyKey": key,
        })

    def test_start_accepts_catalog_and_freezes_version(self):
        _, m, _, _ = self._scout()
        self.assertEqual(m.catalog.version, "cv-api-01")
        self.assertTrue(m.catalog.frozen)

    def test_bind_returns_instance_and_generation(self):
        cred, _, _, _ = self._scout()
        _, res = self._reserve(cred, "k-api-bind")
        attempt = res["challenge"]["attemptId"]
        status, out = self._signed("/agent/challenge/bind", cred, {
            "attemptId": attempt, "challengeId": "c-2s-pair", "pointId": "p12",
        })
        self.assertEqual(status, 200)
        self.assertTrue(out["ok"])
        self.assertEqual(out["challenge"]["generation"], 1)
        self.assertEqual(out["challenge"]["challengeVersion"], "cv-api-01")

    def test_bind_rejects_unknown_challenge(self):
        cred, _, _, _ = self._scout()
        _, res = self._reserve(cred, "k-api-bad")
        attempt = res["challenge"]["attemptId"]
        status, out = self._signed("/agent/challenge/bind", cred, {
            "attemptId": attempt, "challengeId": "c-missing", "pointId": "p12",
        })
        self.assertEqual(status, 200)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "404_CHALLENGE")

    def test_admin_rotate_bumps_generation(self):
        cred, _, _, _ = self._scout()
        _, res = self._reserve(cred, "k-api-rotate")
        attempt = res["challenge"]["attemptId"]
        _, bound = self._signed("/agent/challenge/bind", cred, {
            "attemptId": attempt, "challengeId": "c-2s-pair", "pointId": "p12",
        })
        instance = bound["challenge"]["instanceId"]
        status, out = self._admin("/api/challenge/rotate",
                                  {"instanceId": instance})
        self.assertEqual(status, 200)
        self.assertTrue(out["ok"])
        self.assertEqual(out["instance"]["generation"], 2)

    def test_rotate_requires_admin(self):
        old = webapp.ADMIN_TOKEN
        webapp.ADMIN_TOKEN = "secret-admin"
        try:
            status, _ = self._admin("/api/challenge/rotate",
                                    {"instanceId": "ins-x"}, ok=False)
            self.assertEqual(status, 401)
        finally:
            webapp.ADMIN_TOKEN = old


if __name__ == "__main__":
    unittest.main()
