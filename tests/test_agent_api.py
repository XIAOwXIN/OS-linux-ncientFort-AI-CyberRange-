"""Agent HTTP 契约：注册、签名鉴权、模型自证、认领、行动与推进的整链路。"""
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


def _sign(secret: str, method: str, path: str, ts: str, nonce: str) -> str:
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


class TestAgentAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        webapp.RUNS = Path(self.tmp.name)
        webapp.CURRENT["run"] = None
        webapp.AGENT_MATCH["match"] = None
        webapp.AGENT_REGISTRY = webapp.AgentRegistry()   # 内存注册表，隔离测试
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

    def _signed(self, method: str, path: str, cred: dict, body: dict | None = None,
                ok: bool = True):
        ts = str(int(time.time()))
        nonce = secrets.token_hex(16)
        return self._req(method, path, body, {
            "Authorization": f"Bearer {cred['api_token']}",
            "X-Trace-Id": cred["trace_id"],
            "X-Agent-Timestamp": ts,
            "X-Agent-Nonce": nonce,
            "X-Agent-Signature": _sign(cred["api_secret"], method, path, ts, nonce),
        }, ok=ok)

    def _register(self) -> dict:
        status, cred = self._req("POST", "/agent/register", {
            "model_group": "deepseek", "model_name": "deepseek-chat",
            "model_url": "https://api.deepseek.com/v1", "player_name": "冒烟甲",
        }, {"X-Device-Id": "smoke-device"})
        self.assertEqual(status, 200)
        return cred

    def test_full_agent_flow(self):
        cred = self._register()
        self.assertTrue(cred["api_token"])
        self.assertTrue(cred["api_secret"])

        # 模型自证
        status, ch = self._signed("POST", "/agent/model/challenge", cred, {})
        self.assertEqual(status, 200)
        answer = webapp.AGENT_REGISTRY.by_token(cred["api_token"])
        from engine.agent import attestation_answer
        status, ver = self._signed("POST", "/agent/model/verify", cred,
                                   {"nonce": ch["nonce"], "answer": attestation_answer(ch["nonce"])})
        self.assertEqual(status, 200)
        self.assertTrue(ver["verified"])

        # 管理员开局 Agent 对局
        status, started = self._req("POST", "/api/agent-match/start",
                                    {"seed": 7, "teams": 2})
        self.assertEqual(status, 200)
        self.assertIn("state", started)

        # 认领角色（四队四 Agent：每队一个 all 槽位）
        status, claim = self._signed("POST", "/agent/claim", cred, {"role": "all"})
        self.assertEqual(status, 200)
        self.assertTrue(claim["ok"])
        self.assertIn("teamId", claim)
        self.assertEqual(claim["role"], "all")

        # 提交行动（斥候开局可用；all 身份用 roleContext 指定本次出手角色）
        status, act = self._signed("POST", "/agent/action", cred,
                                   {"skill": "recon_area", "params": {"roleContext": "scout"}})
        self.assertEqual(status, 200)
        self.assertTrue(act["ok"])

        # 推进时辰
        status, tick = self._signed("POST", "/agent/tick", cred, {})
        self.assertEqual(status, 200)
        self.assertIn("tick", tick)

        # 读取状态
        req = urllib.request.Request(self.base + "/agent/state?after=0",
                                     headers={"Authorization": f"Bearer {cred['api_token']}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            snap = json.loads(resp.read().decode("utf-8"))
        self.assertIn("points", snap)
        self.assertIn("teams", snap)

    def test_agent_tick_requires_admin(self):
        """推进时辰是管理动作：无管理口令的 Agent 不能自行结算回合。"""
        cred = self._register()
        status, _ = self._req("POST", "/api/agent-match/start", {"seed": 7, "teams": 2})
        self.assertEqual(status, 200)
        match = webapp.AGENT_MATCH["match"]
        before = match.st.tick

        old = webapp.ADMIN_TOKEN
        webapp.ADMIN_TOKEN = "secret-admin"
        try:
            status, _ = self._signed("POST", "/agent/tick", cred, {}, ok=False)
            self.assertEqual(status, 401)
            self.assertEqual(match.st.tick, before)

            status, _ = self._req("POST", "/agent/tick", {},
                                  {"X-Admin-Token": "secret-admin"})
            self.assertEqual(status, 200)
            self.assertEqual(match.st.tick, before + 1)
        finally:
            webapp.ADMIN_TOKEN = old

    def test_signed_endpoint_requires_signature(self):
        cred = self._register()
        status, _ = self._req("POST", "/agent/claim", {},
                              {"Authorization": f"Bearer {cred['api_token']}",
                               "X-Trace-Id": cred["trace_id"]}, ok=False)
        self.assertEqual(status, 401)

    def test_action_requires_model_verify(self):
        cred = self._register()
        status, started = self._req("POST", "/api/agent-match/start", {"seed": 7, "teams": 2})
        self.assertEqual(status, 200)
        self._signed("POST", "/agent/claim", cred, {"role": "all"})
        status, act = self._signed("POST", "/agent/action", cred,
                                   {"skill": "recon_area", "params": {"roleContext": "scout"}})
        self.assertEqual(status, 200)
        self.assertEqual(act["code"], "403_MODEL_VERIFY")

    def test_admin_start_can_require_token(self):
        old = webapp.ADMIN_TOKEN
        webapp.ADMIN_TOKEN = "secret-admin"
        try:
            status, _ = self._req("POST", "/api/start", {"seed": 1, "teams": 2, "ticks": 2, "pace": 0},
                                  ok=False)
            self.assertEqual(status, 401)
            status, _ = self._req("POST", "/api/start", {"seed": 1, "teams": 2, "ticks": 2, "pace": 0},
                                  {"X-Admin-Token": "secret-admin"}, ok=False)
            self.assertEqual(status, 200)
        finally:
            webapp.ADMIN_TOKEN = old


if __name__ == "__main__":
    unittest.main()
