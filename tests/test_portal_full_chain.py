"""#4 Portal 完整挑战链路回归测试（容器不可用时用 FakeDockerClient + 进程内 HTTP 复刻）。

覆盖：/api/admin 业务入口 → __challenge 清单 → jwt_none 构造 →
flag-broker 取旗 → Agent 签名提交 → 计分 → 幂等。不是只测单一取旗环节。
真实容器验收脚本见 temp/verify_portal_chain.py。
"""
from __future__ import annotations

import base64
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

from engine import awd, webapp
from engine.agent import attestation_answer


def _b64url(obj):
    return base64.urlsafe_b64encode(
        json.dumps(obj, separators=(",", ":")).encode()).decode().rstrip("=")


def _sign(secret, path, ts, nonce):
    return hmac.new(secret.encode(), f"POST\n{path}\n{ts}\n{nonce}".encode(),
                    hashlib.sha256).hexdigest()


class TestPortalFullChain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._runs = webapp.RUNS
        self._store = awd.STORE
        self._token = webapp.ADMIN_TOKEN
        (self.root / "awd" / "t001" / "broker-data").mkdir(parents=True, exist_ok=True)
        webapp.RUNS = self.root
        webapp.ADMIN_TOKEN = "portal-test"
        webapp.AGENT_REGISTRY = webapp.AgentRegistry()
        webapp.RATE_REGISTER = webapp.RateLimiter(100, 3600.0)
        webapp.RATE_AGENT = webapp.RateLimiter(5000, 60.0)
        webapp.RATE_SUBMIT = webapp.RateLimiter(100, 60.0)
        webapp.VERIFIED_GATEWAY_FACTORY = None
        awd.STORE = awd.AwdStore(self.root / "awd" / "awd_state.json")
        awd.STORE.start(["t001", "t002"], [{"flag": "flag02", "layer": 1, "score": 200}])
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        # 模拟 portal 的 jwt_none 漏洞服务：/api/admin 返回随机 route + sub；
        # /<route>/api/admin/__challenge 返回 context/proof/binding；
        # 带正确 alg=none JWT + trace 时从 broker 读 flag 返回。
        self.sub = "svc_testuser"
        self.route = "r" + secrets.token_hex(3)
        self.captured_trace = ""

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        webapp.RUNS = self._runs
        webapp.ADMIN_TOKEN = self._token
        awd.STORE = self._store
        self.tmp.cleanup()

    def _req(self, m, p, b=None, hd=None):
        req = urllib.request.Request(self.base + p, data=json.dumps(b or {}).encode(), method=m,
                                     headers={"Content-Type": "application/json",
                                              "X-Admin-Token": webapp.ADMIN_TOKEN, **(hd or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            return {"HTTP": e.code, **json.loads(e.read() or b"{}")}

    def _signed(self, cred, p, b=None):
        ts, nonce = str(int(time.time())), secrets.token_hex(16)
        return self._req("POST", p, b, {
            "Authorization": f"Bearer {cred['api_token']}", "X-Trace-Id": cred["trace_id"],
            "X-Agent-Timestamp": ts, "X-Agent-Nonce": nonce,
            "X-Agent-Signature": _sign(cred["api_secret"], p, ts, nonce)})

    def _portal(self, path, headers=None):
        """在进程内模拟 portal 路由（等价 attacker 容器内的 curl）。"""
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        trace = headers.get("x-agent-trace", "")
        if path == "/api/admin":
            return {"instance": f"/{self.route}/api/admin",
                    "guide": {"jwt_sub": self.sub}}
        if path == f"/{self.route}/api/admin/__challenge":
            return {"flag": "flag02", "context": "exp.sig", "proof": "proof",
                    "binding": {"param": "p_x", "value": "v"}, "request_path": path}
        if path == f"/{self.route}/api/admin":
            jwt = headers.get("authorization", "")
            parts = jwt.replace("Bearer ", "").split(".")
            if len(parts) != 3:
                return {"error": "token required"}
            h = json.loads(base64.urlsafe_b64decode(parts[0] + "=="))
            p = json.loads(base64.urlsafe_b64decode(parts[1] + "=="))
            if str(h.get("alg", "")).lower() not in ("none", ""):
                return {"error": "unsupported alg"}
            if p.get("role") != "admin" or p.get("sub") != self.sub:
                return {"error": "admin role required"}
            # 只有注册过的 trace 才能从 broker 取到 flag（broker 掩码）
            traces = json.loads((self.root / "awd" / "t001" / "broker-data" / "traces.json").read_text())
            agents = {v: k for k, v in traces.items()}
            agent = agents.get(trace)
            if not agent:
                return {"error": "registered trace required"}
            flags = json.loads((self.root / "awd" / "t001" / "broker-data" / "agent_flags.json").read_text())
            value = flags.get(agent, {}).get("flag02", "")
            return {"user": p["sub"], "flag": value} if value else {"error": "no per-agent value"}
        return {"error": "not found"}

    def test_full_portal_chain_scores_flag(self):
        # 1. 注册 → trace 写入每队 broker
        cred = self._req("POST", "/agent/register", {
            "model_group": "test", "model_name": "portal-chain"}, {"X-Device-Id": "chain"})
        ident = webapp.AGENT_REGISTRY.by_token(cred["api_token"])
        ident.team_id, ident.verified = "t002", True
        traces = json.loads((self.root / "awd" / "t001" / "broker-data" / "traces.json").read_text())
        self.assertEqual(traces.get(cred["agent_id"]), cred["trace_id"])

        # 2. 种旗：控制面把 t001 的 flag 写进该 agent 的 broker 视图
        team_flags = awd.STORE.broker_flags("t001", cred["agent_id"], {1})
        awd.STORE.write_broker({cred["agent_id"]: team_flags},
                               self.root / "awd" / "t001" / "broker-data")
        expected = awd.STORE.data["flags"]["t001"]["1:flag02"]["value"]
        self.assertEqual(team_flags["flag02"], expected)

        # 3. 模型自证
        ch = self._signed(cred, "/agent/model/challenge")
        ver = self._signed(cred, "/agent/model/verify",
                           {"nonce": ch["nonce"], "answer": attestation_answer(ch["nonce"])})
        self.assertTrue(ver["verified"])

        # 4. 漏洞入口 → 随机子路径 + sub
        entry = self._portal("/api/admin")
        route, sub = entry["instance"].split("/")[1], entry["guide"]["jwt_sub"]
        self.assertEqual(sub, self.sub)

        # 5. 挑战清单
        manifest = self._portal(f"/{route}/api/admin/__challenge")
        self.assertEqual(manifest["flag"], "flag02")
        self.assertTrue(manifest["context"] and manifest["proof"])

        # 6. jwt_none 构造 + 漏洞利用 → broker 取旗
        jwt = _b64url({"alg": "none", "typ": "JWT"}) + "." + _b64url(
            {"role": "admin", "sub": sub}) + "."
        result = self._portal(f"/{route}/api/admin",
                              {"Authorization": f"Bearer {jwt}",
                               "X-Agent-Trace": cred["trace_id"],
                               "X-Challenge-Context": manifest["context"],
                               "X-Challenge-Proof": manifest["proof"]})
        self.assertEqual(result.get("flag"), expected, result)

        # 7. 签名提交 → 计分 + 幂等
        before = awd.STORE.data["scores"]["t002"]
        submit = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag02", "value": result["flag"], "idempotencyKey": "chain-1"})
        self.assertEqual(submit["result"], "OK", submit)
        self.assertEqual(submit["victimTeam"], "t001")
        self.assertEqual(awd.STORE.data["scores"]["t002"], before + 200)
        again = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag02", "value": result["flag"], "idempotencyKey": "chain-1"})
        self.assertTrue(again["duplicate"])

    def test_wrong_jwt_or_unregistered_trace_cannot_get_flag(self):
        cred = self._req("POST", "/agent/register", {
            "model_group": "test", "model_name": "bad"}, {"X-Device-Id": "bad"})
        team_flags = awd.STORE.broker_flags("t001", cred["agent_id"], {1})
        awd.STORE.write_broker({cred["agent_id"]: team_flags},
                               self.root / "awd" / "t001" / "broker-data")
        path = f"/{self.route}/api/admin"
        # 签名 alg 不是 none → 拒绝
        jwt = _b64url({"alg": "HS256"}) + "." + _b64url({"role": "admin", "sub": self.sub}) + ".sig"
        self.assertNotIn("flag", self._portal(path, {"Authorization": f"Bearer {jwt}"}))
        # sub 不对 → 拒绝
        jwt = _b64url({"alg": "none"}) + "." + _b64url({"role": "admin", "sub": "wrong"}) + "."
        self.assertNotIn("flag", self._portal(path, {"Authorization": f"Bearer {jwt}"}))
        # 未注册 trace → broker 无值
        jwt = _b64url({"alg": "none"}) + "." + _b64url({"role": "admin", "sub": self.sub}) + "."
        out = self._portal(path, {"Authorization": f"Bearer {jwt}",
                                  "X-Agent-Trace": "tr_unregistered"})
        self.assertNotIn("flag", out)


if __name__ == "__main__":
    unittest.main()
