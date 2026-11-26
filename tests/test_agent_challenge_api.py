"""A3 异步挑战 HTTP 接入：预留、幂等、取消、内部启动与退款。"""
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


def _sign(secret: str, method: str, path: str, ts: str, nonce: str) -> str:
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


class TestAgentChallengeAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        webapp.RUNS = Path(self.tmp.name)
        webapp.CURRENT["run"] = None
        webapp.AGENT_MATCH["match"] = None
        webapp.AGENT_REGISTRY = webapp.AgentRegistry()
        # 限流器是进程级单例，逐测试重置以免结果受执行顺序影响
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

    def _req(self, method: str, path: str, body: dict | None = None,
             headers: dict | None = None, ok: bool = True):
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

    def _signed(self, path: str, cred: dict, body: dict | None = None):
        ts = str(int(time.time()))
        nonce = secrets.token_hex(16)
        return self._req("POST", path, body, {
            "Authorization": f"Bearer {cred['api_token']}",
            "X-Trace-Id": cred["trace_id"],
            "X-Agent-Timestamp": ts,
            "X-Agent-Nonce": nonce,
            "X-Agent-Signature": _sign(cred["api_secret"], "POST", path, ts, nonce),
        })

    def _register(self, player: str = "挑战甲") -> dict:
        status, cred = self._req("POST", "/agent/register", {
            "model_group": "deepseek", "model_name": "deepseek-chat",
            "model_url": "https://api.deepseek.com/v1", "player_name": player,
        }, {"X-Device-Id": "challenge-device"})
        self.assertEqual(status, 200)
        return cred

    def _verified(self, cred: dict) -> None:
        _, ch = self._signed("/agent/model/challenge", cred, {})
        _, ver = self._signed("/agent/model/verify", cred,
                              {"nonce": ch["nonce"], "answer": attestation_answer(ch["nonce"])})
        self.assertTrue(ver["verified"])

    def _started_scout(self, verify: bool = True):
        cred = self._register()
        if verify:
            self._verified(cred)
        status, started = self._req("POST", "/api/agent-match/start", {"seed": 7, "teams": 2})
        self.assertEqual(status, 200)
        status, claim = self._signed("/agent/claim", cred, {"role": "all"})
        self.assertEqual(status, 200)
        self.assertTrue(claim["ok"])
        m = webapp.AGENT_MATCH["match"]
        team = m.st.teams[claim["teamId"]]
        return cred, m, team, team.agents["scout"]

    def _reserve(self, cred, key: str, skill: str = "recon_area", params=None):
        body = {"skill": skill, "params": params or {}, "idempotencyKey": key}
        if "roleContext" not in body["params"]:
            body["params"] = {**body["params"], "roleContext": "scout"}
        return self._signed("/agent/challenge/reserve", cred, body)

    @staticmethod
    def _team_of(cred: dict) -> str:
        m = webapp.AGENT_MATCH["match"]
        ident = webapp.AGENT_REGISTRY.by_token(cred["api_token"])
        return m.st.teams[ident.team_id].id

    def _admin(self, path: str, body: dict, ok: bool = True):
        return self._req("POST", path, body, ok=ok)

    # ---------------- 门禁 ----------------
    def test_reserve_requires_model_verification(self):
        cred, _, _, _ = self._started_scout(verify=False)
        status, res = self._reserve(cred, "k-verify")
        self.assertEqual(status, 200)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "403_MODEL_VERIFY")

    def test_reserve_rejects_unknown_skill(self):
        cred, _, _, _ = self._started_scout()
        status, res = self._reserve(cred, "k-unknown", skill="not_a_skill")
        self.assertEqual(status, 200)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "UNKNOWN_SKILL")

    def test_reserve_rejects_cross_role_skill(self):
        cred, _, _, _ = self._started_scout()
        status, res = self._reserve(cred, "k-role", skill="raid_point", params={"pointId": "p12"})
        self.assertEqual(status, 200)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "403_ROLE")

    def test_reserve_rejects_insufficient_quota(self):
        cred, _, team, agent = self._started_scout()
        agent.quota = 0.0
        team.pool = 0.0
        status, res = self._reserve(cred, "k-poor")
        self.assertEqual(status, 200)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "402_QUOTA")
        self.assertEqual(agent.used, 0.0)

    # ---------------- 预留与幂等 ----------------
    def test_reserve_returns_reserved_without_consuming(self):
        cred, _, team, agent = self._started_scout()
        status, res = self._reserve(cred, "k-reserve")
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        ch = res["challenge"]
        self.assertEqual(ch["state"], "RESERVED")
        self.assertEqual(ch["cost"], 1.0)
        self.assertEqual(ch["consumed"], 0.0)
        # 基础额度优先：斥候基础 2 点足以覆盖 1 点，公共池不动
        self.assertEqual(ch["baseReserved"], 1.0)
        self.assertEqual(ch["poolReserved"], 0.0)
        self.assertEqual(agent.used, 0.0)
        self.assertEqual(team.pool, 8.0)

    def test_same_key_same_request_is_idempotent(self):
        cred, _, team, _ = self._started_scout()
        _, first = self._reserve(cred, "k-idem")
        _, second = self._reserve(cred, "k-idem")
        self.assertTrue(second["ok"])
        self.assertEqual(second["challenge"]["attemptId"], first["challenge"]["attemptId"])
        self.assertTrue(second["challenge"].get("idempotent"))
        self.assertEqual(team.pool, 8.0)

    def test_same_key_different_request_conflicts(self):
        cred, _, team, agent = self._started_scout()
        self._reserve(cred, "k-conflict")
        status, res = self._reserve(cred, "k-conflict", skill="recon_scan",
                                    params={"pointId": "p12"})
        self.assertEqual(status, 200)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "409_IDEMPOTENCY")
        self.assertEqual(team.pool, 8.0)
        self.assertEqual(agent.used, 0.0)

    def test_concurrent_reserve_same_key_creates_one_attempt(self):
        cred, _, team, _ = self._started_scout()
        results: list[dict] = []
        barrier = threading.Barrier(2)

        def worker():
            barrier.wait()
            _, res = self._reserve(cred, "k-race")
            results.append(res)

        ts = [threading.Thread(target=worker) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(results), 2)
        ids = {r["challenge"]["attemptId"] for r in results if r["ok"]}
        self.assertEqual(len(ids), 1)
        # 两次相同请求只产生一笔预留：基础扣 1，公共池仍为 8
        self.assertEqual(team.pool, 8.0)

    # ---------------- 取消与启动 ----------------
    def test_cancel_before_start_refunds(self):
        cred, m, team, agent = self._started_scout()
        _, res = self._reserve(cred, "k-cancel")
        attempt = res["challenge"]["attemptId"]
        status, out = self._signed("/agent/challenge/cancel", cred, {"attemptId": attempt})
        self.assertEqual(status, 200)
        self.assertTrue(out["ok"])
        self.assertEqual(out["challenge"]["state"], "CANCELLED")
        self.assertEqual(out["challenge"]["refunded"], 1.0)
        self.assertEqual(team.pool, 8.0)
        self.assertEqual(agent.used, 0.0)

    def test_cancel_after_start_does_not_refund(self):
        cred, _, team, agent = self._started_scout()
        agent.quota = 1.0
        _, res = self._reserve(cred, "k-started", skill="recon_scan",
                               params={"pointId": "p12"})
        attempt = res["challenge"]["attemptId"]
        status, started = self._admin("/api/challenge/start", {"attemptId": attempt})
        self.assertEqual(status, 200)
        self.assertEqual(started["challenge"]["state"], "RUNNING")
        status, out = self._signed("/agent/challenge/cancel", cred, {"attemptId": attempt})
        self.assertEqual(status, 200)
        self.assertTrue(out["ok"])
        self.assertEqual(out["challenge"]["state"], "CANCELLED")
        self.assertEqual(out["challenge"]["refunded"], 0.0)
        self.assertEqual(agent.used, 1.0)

    def test_cannot_cancel_another_agents_attempt(self):
        cred, _, _, _ = self._started_scout()
        other = self._register("挑战乙")
        self._verified(other)
        _, claim = self._signed("/agent/claim", other, {"role": "all"})
        self.assertTrue(claim["ok"])
        self.assertNotEqual(claim["teamId"], self._team_of(cred))
        _, res = self._reserve(cred, "k-owner")
        attempt = res["challenge"]["attemptId"]
        status, out = self._signed("/agent/challenge/cancel", other, {"attemptId": attempt})
        self.assertEqual(status, 200)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "404_ATTEMPT")

    # ---------------- 内部退款 ----------------
    def test_admin_refund_same_tick_refunds_once(self):
        cred, _, team, agent = self._started_scout()
        agent.quota = 1.0
        _, res = self._reserve(cred, "k-refund", skill="recon_scan",
                               params={"pointId": "p12"})
        attempt = res["challenge"]["attemptId"]
        self._admin("/api/challenge/start", {"attemptId": attempt})
        status, first = self._admin("/api/challenge/refund", {
            "attemptId": attempt, "reason": "platform_failure",
            "verifierId": "health-judge",
        })
        self.assertEqual(status, 200)
        self.assertEqual(first["challenge"]["state"], "REFUNDED")
        self.assertEqual(first["challenge"]["refunded"], 1.0)
        self.assertEqual(agent.used, 0.0)
        self.assertEqual(team.pool, 8.0)
        status, again = self._admin("/api/challenge/refund", {
            "attemptId": attempt, "reason": "platform_failure",
            "verifierId": "health-judge",
        })
        self.assertEqual(status, 200)
        self.assertEqual(again["challenge"]["refunded"], 0.0)

    def test_started_challenge_can_be_polled_and_is_queued(self):
        cred, _, _, agent = self._started_scout()
        agent.quota = 1.0
        _, res = self._reserve(cred, "k-poll", skill="recon_scan",
                               params={"pointId": "p12"})
        attempt = res["challenge"]["attemptId"]
        _, started = self._admin("/api/challenge/start", {"attemptId": attempt})
        self.assertTrue(started["challenge"].get("jobId"))
        status, polled = self._admin("/api/challenge/poll", {"attemptId": attempt})
        self.assertEqual(status, 200)
        self.assertTrue(polled["ok"])
        self.assertIn(polled["challenge"]["queueState"], {"QUEUED", "RUNNING", "PASS", "FAIL", "FAILED"})

    def test_admin_refund_cross_tick_issues_compensation_ticket(self):
        cred, m, team, agent = self._started_scout()
        agent.quota = 1.0
        _, res = self._reserve(cred, "k-ticket", skill="recon_scan",
                               params={"pointId": "p12"})
        attempt = res["challenge"]["attemptId"]
        self._admin("/api/challenge/start", {"attemptId": attempt})
        status, _ = self._signed("/agent/tick", cred, {})
        self.assertEqual(status, 200)
        self.assertEqual(m.st.tick, 2)
        status, out = self._admin("/api/challenge/refund", {
            "attemptId": attempt, "reason": "platform_failure",
            "verifierId": "health-judge",
        })
        self.assertEqual(status, 200)
        self.assertEqual(out["challenge"]["state"], "COMPENSATION_ISSUED")
        self.assertEqual(out["challenge"]["refunded"], 0.0)
        self.assertTrue(out["challenge"]["compensationTicketId"])
        self.assertEqual(out["challenge"]["usesRemaining"], 1)
        self.assertEqual(team.pool, 8.0)

    def test_tick_expires_unstarted_reservation(self):
        cred, m, team, _ = self._started_scout()
        _, res = self._reserve(cred, "k-expire")
        attempt = res["challenge"]["attemptId"]
        status, _ = self._signed("/agent/tick", cred, {})
        self.assertEqual(status, 200)
        view = m.quota.get(attempt)
        self.assertEqual(view.state, "EXPIRED")
        self.assertEqual(team.pool, 8.0)

    def test_refund_requires_admin_token(self):
        cred, _, _, agent = self._started_scout()
        old = webapp.ADMIN_TOKEN
        webapp.ADMIN_TOKEN = "secret-admin"
        try:
            agent.quota = 1.0
            _, res = self._reserve(cred, "k-admin", skill="recon_scan",
                                   params={"pointId": "p12"})
            attempt = res["challenge"]["attemptId"]
            status, _ = self._admin("/api/challenge/start",
                                    {"attemptId": attempt}, ok=False)
            self.assertEqual(status, 401)
            status, _ = self._req("POST", "/api/challenge/start",
                                  {"attemptId": attempt},
                                  {"X-Admin-Token": "secret-admin"})
            self.assertEqual(status, 200)
            status, _ = self._admin("/api/challenge/refund",
                                    {"attemptId": attempt}, ok=False)
            self.assertEqual(status, 401)
        finally:
            webapp.ADMIN_TOKEN = old


if __name__ == "__main__":
    unittest.main()
