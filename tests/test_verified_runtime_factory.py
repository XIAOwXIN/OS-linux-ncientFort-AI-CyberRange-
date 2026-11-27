"""#1 VERIFIED_GATEWAY_FACTORY 纯代码装配：verified 模式真实开局与闭环。

风险：
1. 工厂默认 None，verified 开局永远 503。
2. 工厂装配链缺一环（采集器未信任/证据库不一致）即 verifiedEligible=False。
3. 裁判期望值由 Agent 请求决定 → 可伪造 PASS。
4. 回执把 expectedValue 泄露给 Agent。
5. 对局关闭不释放证据/回执/奖励 SQLite。

失败响应：检查 engine/verified_runtime.py 的 VerifiedRuntime.factory、
AgentMatch.bind_challenge 的期望值解析、tool_submit/poll_challenge 的脱敏、
AgentMatch.close 的 _close_gateway。
"""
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

from engine import awd, webapp
from engine.agent import attestation_answer
from engine.c2_sandbox import FakeDockerClient
from engine.verified_runtime import RuntimeSettings, VerifiedRuntime

IMAGE = "registry/l1-portal@sha256:" + "a" * 64
DECOY_VALUE = "flag{decoy}"

CATALOG = {
    "challengeVersion": "cv-verified-01",
    "challenges": [{
        "challengeId": "c-portal-jwt", "star": 1, "stages": ["FINAL"],
        "flagId": "flag02",
        "allowedTools": ["http.get"], "allowedTargets": ["t001"],
        "maxCalls": 2, "maxOutputBytes": 256, "maxWallTimeMs": 2000,
    }],
}


class AnswerDocker(FakeDockerClient):
    """在目标容器内 /answers/flag02 放一份真实 flag，供采集器读取。"""

    def __init__(self, answers: dict[str, str]):
        super().__init__()
        self.answers = answers
        self.exec_log: list[list[str]] = []

    def execute(self, container_id, command, timeout, output_bytes):
        self.exec_log.append(list(command))
        if command[:1] == ["cat"]:
            name = command[1].rsplit("/", 1)[-1]
            if name in self.answers:
                return {"state": "SUCCEEDED", "output": self.answers[name] + "\n", "exitCode": 0}
            return {"state": "FAILED", "output": "", "exitCode": 1}
        return {"state": "SUCCEEDED", "output": "ok", "exitCode": 0}


def _sign(secret, method, path, ts, nonce):
    return hmac.new(secret.encode(), f"{method}\n{path}\n{ts}\n{nonce}".encode(),
                    hashlib.sha256).hexdigest()


class TestVerifiedRuntimeFactory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._runs, self._factory = webapp.RUNS, webapp.VERIFIED_GATEWAY_FACTORY
        self._store = awd.STORE
        webapp.RUNS = self.root
        webapp.AGENT_MATCH["match"] = None
        webapp.AGENT_REGISTRY = webapp.AgentRegistry()
        awd.STORE = awd.AwdStore(self.root / "awd_state.json")
        awd.STORE.start(["t001", "t002"], [{"flag": "flag02", "layer": 1, "score": 200}])
        self.docker = AnswerDocker({})
        # 靶场容器内的 /answers 与控制面 flag 保持一致（等价于 awd_stack.materialize_flags）
        self.docker.answers["flag02"] = awd.STORE.data["flags"]["t001"]["1:flag02"]["value"]
        self.real_value = self.docker.answers["flag02"]
        settings = RuntimeSettings(collector_key=b"c-key", verifier_key=b"v-key")
        self.runtime = VerifiedRuntime(
            settings, docker=self.docker, target_images={"t001": IMAGE},
            target_profiles={"t001": {"kind": "service"}})
        webapp.VERIFIED_GATEWAY_FACTORY = self.runtime.factory
        self._token = webapp.ADMIN_TOKEN
        webapp.ADMIN_TOKEN = "verified-test-admin"
        webapp.RATE_REGISTER = webapp.RateLimiter(100, 3600.0)
        webapp.RATE_AGENT = webapp.RateLimiter(2000, 60.0)
        webapp.RATE_START = webapp.RateLimiter(100, 60.0)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        webapp._close_agent_match("test")
        self.httpd.shutdown()
        self.httpd.server_close()
        webapp.RUNS, webapp.VERIFIED_GATEWAY_FACTORY = self._runs, self._factory
        webapp.ADMIN_TOKEN = self._token
        awd.STORE = self._store
        self.tmp.cleanup()

    def _req(self, method, path, body=None, headers=None):
        data = json.dumps(body or {}).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json",
                                              "X-Admin-Token": webapp.ADMIN_TOKEN,
                                              **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def _signed(self, cred, path, body=None):
        ts, nonce = str(int(time.time())), secrets.token_hex(16)
        return self._req("POST", path, body, {
            "Authorization": f"Bearer {cred['api_token']}", "X-Trace-Id": cred["trace_id"],
            "X-Agent-Timestamp": ts, "X-Agent-Nonce": nonce,
            "X-Agent-Signature": _sign(cred["api_secret"], "POST", path, ts, nonce)})

    def _agent(self, name):
        _, cred = self._req("POST", "/agent/register", {
            "model_group": "test", "model_name": "verified-agent", "player_name": name},
            {"X-Device-Id": name})
        _, ch = self._signed(cred, "/agent/model/challenge")
        _, ok = self._signed(cred, "/agent/model/verify",
                             {"nonce": ch["nonce"], "answer": attestation_answer(ch["nonce"])})
        assert ok["verified"]
        return cred

    def test_configure_verified_runtime_disabled_keeps_factory_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(webapp.configure_verified_runtime({"verified": {"enabled": False}}, Path(tmp)))
            self.assertIs(webapp.VERIFIED_GATEWAY_FACTORY.__self__, self.runtime)

    def test_configure_verified_runtime_enabled_builds_factory(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = webapp.configure_verified_runtime({
                "verified": {"enabled": True, "targets": [
                    {"targetId": "p01", "image": IMAGE},
                    {"targetId": "t001", "image": IMAGE, "container": "yl-awd-t001-l1-portal-1"},
                ]}}, Path(tmp))
            self.assertIsNotNone(runtime)
            self.assertIs(webapp.VERIFIED_GATEWAY_FACTORY.__self__, runtime)
            self.assertEqual(runtime.target_images, {"p01": IMAGE, "t001": IMAGE})
            self.assertEqual(runtime.target_profiles["t001"]["attach"], True)
            self.assertNotIn("attach", runtime.target_profiles["p01"])
            webapp.VERIFIED_GATEWAY_FACTORY = self.runtime.factory

    def test_configure_verified_runtime_rejects_unpinned_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                webapp.configure_verified_runtime({"verified": {"enabled": True, "targets": [
                    {"targetId": "p01", "image": "registry/l1-portal:latest"}]}}, Path(tmp))

    def test_attach_profile_reuses_running_container_without_docker_run(self):
        """attach 模式：目标已在每队靶场栈里运行，TargetRunner 不得再起一个容器。"""
        self.docker.containers["ctr-live"] = {"spec": None, "state": "RUNNING"}
        runtime = VerifiedRuntime(
            RuntimeSettings(collector_key=b"c", verifier_key=b"v"), docker=self.docker,
            target_images={"t001": IMAGE},
            target_profiles={"t001": {"kind": "service", "attach": True,
                                      "container": "ctr-live"}})
        gateway = runtime.factory(type("M", (), {"out": self.root / "m1",
                                                  "generations": None})())
        runner = gateway.runner.target_runner
        view = runner.create("t001", "ins-1", "t001", 1)
        self.assertEqual(view["containerId"], "ctr-live")
        self.assertEqual(len(self.docker.containers), 1)
        self.assertTrue(runner.reset("ins-1", 2)["generation"] == 2)
        self.assertEqual(len(self.docker.containers), 1, "attach 目标轮换代次不得重建容器")
        runner.destroy("ins-1")
        self.assertEqual(self.docker.containers["ctr-live"]["state"], "RUNNING")
        gateway.close()

    def test_attach_profile_requires_running_container(self):
        runtime = VerifiedRuntime(
            RuntimeSettings(collector_key=b"c", verifier_key=b"v"), docker=self.docker,
            target_images={"t001": IMAGE},
            target_profiles={"t001": {"kind": "service", "attach": True,
                                      "container": "ctr-missing"}})
        gateway = runtime.factory(type("M", (), {"out": self.root / "m2",
                                                  "generations": None})())
        try:
            with self.assertRaises(RuntimeError):
                gateway.runner.target_runner.create("t001", "ins-1", "t001", 1)
        finally:
            gateway.close()

    def test_verified_match_starts_and_closes_to_real_pass(self):
        """开局 → 认领 → 预留 → 绑定 → 启动 → RPC → 裁判 PASS → 奖励发放 → 关闭释放。"""
        status, created = self._req("POST", "/api/agent-match/start", {
            "seed": 11, "teams": 2, "executionMode": "verified", "catalog": CATALOG})
        self.assertEqual(status, 200, created)
        match = webapp.AGENT_MATCH["match"]
        self.assertEqual(match.execution_mode, "verified")
        self.assertTrue(match.tool_health()["verifiedEligible"], match.tool_health())
        self.assertTrue(callable(match.tool_gateway.close))

        cred = self._agent("verified-alpha")
        _, claim = self._signed(cred, "/agent/claim", {"role": "all", "teamId": "t001"})
        self.assertTrue(claim["ok"], claim)
        # 单 Agent 模式下 roleContext=scout 走斥候技能，recon_area 成本 1 可异步预留
        _, res = self._signed(cred, "/agent/challenge/reserve", {
            "skill": "recon_area", "params": {"roleContext": "scout"},
            "idempotencyKey": "v-res-1"})
        self.assertTrue(res["ok"], res)
        attempt = res["challenge"]["attemptId"]
        _, bound = self._signed(cred, "/agent/challenge/bind", {
            "attemptId": attempt, "challengeId": "c-portal-jwt", "pointId": "t001"})
        self.assertTrue(bound["ok"], bound)
        self.assertEqual(bound["challenge"]["expectedFlagId"], "flag02")
        self.assertNotIn("expectedValue", bound["challenge"])

        _, started = self._signed(cred, "/agent/challenge/start", {"attemptId": attempt})
        self.assertTrue(started["ok"], started)
        self.assertEqual(started["executionMode"], "verified")

        rpc = {"attemptId": attempt, "toolId": "http.get", "targetId": "t001",
               "arguments": {}, "idempotencyKey": "v-rpc-1"}
        _, result = self._signed(cred, "/agent/challenge/rpc", rpc)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["receipt"]["decision"], "PASS", result)
        self.assertEqual(result["reward"]["amount"], 1)
        self.assertNotIn("expectedValue", result)
        self.assertNotIn("expectedValue", result["receipt"])
        self.assertIn(["cat", "/answers/flag02"], self.docker.exec_log)

        _, polled = self._signed(cred, "/agent/challenge/poll", {"attemptId": attempt})
        self.assertEqual(polled["challenge"]["state"], "PASS")
        self.assertNotIn("expectedValue", json.dumps(polled))
        snap = match.snapshot()
        self.assertNotIn("expectedValue", json.dumps(snap["challengeBindings"]))
        self.assertEqual(match.tool_gateway.reward_ledger.balance("t001"), 1)

        # 幂等：同键不重复执行、不重复发奖
        _, again = self._signed(cred, "/agent/challenge/rpc", rpc)
        self.assertEqual(again["executionId"], result["executionId"])
        self.assertEqual(match.tool_gateway.reward_ledger.balance("t001"), 1)
        self.assertEqual(len(self.docker.exec_log), 2)  # 1 次工具 + 1 次采集

        store = match.tool_gateway.evidence_store
        verifier = match.tool_gateway.verifier
        ledger = match.tool_gateway.reward_ledger
        webapp._close_agent_match("test")
        self.assertIsNone(store.db)
        self.assertIsNone(verifier.receipt_db)
        with self.assertRaises(Exception):
            ledger.db.execute("SELECT 1")

    def test_wrong_flag_value_fails_and_no_reward(self):
        """目标容器里是另一个值：裁判 FAIL，不发奖，Agent 看不到期望值。"""
        self.docker.answers["flag02"] = DECOY_VALUE
        status, _ = self._req("POST", "/api/agent-match/start", {
            "seed": 12, "teams": 2, "executionMode": "verified", "catalog": CATALOG})
        self.assertEqual(status, 200)
        cred = self._agent("verified-beta")
        self._signed(cred, "/agent/claim", {"role": "all", "teamId": "t001"})
        _, res = self._signed(cred, "/agent/challenge/reserve", {
            "skill": "recon_area", "params": {"roleContext": "scout"},
            "idempotencyKey": "v-res-2"})
        attempt = res["challenge"]["attemptId"]
        self._signed(cred, "/agent/challenge/bind", {
            "attemptId": attempt, "challengeId": "c-portal-jwt", "pointId": "t001"})
        self._signed(cred, "/agent/challenge/start", {"attemptId": attempt})
        _, result = self._signed(cred, "/agent/challenge/rpc", {
            "attemptId": attempt, "toolId": "http.get", "targetId": "t001",
            "arguments": {}, "idempotencyKey": "v-rpc-2"})
        self.assertEqual(result["receipt"]["decision"], "FAIL")
        self.assertEqual(result["reward"]["amount"], 0)
        self.assertNotIn(self.real_value, json.dumps(result))

    def test_agent_cannot_forge_expected_value_in_rpc(self):
        """Agent 在 RPC 里塞 expectedValue 不得覆盖服务端绑定值。"""
        status, _ = self._req("POST", "/api/agent-match/start", {
            "seed": 13, "teams": 2, "executionMode": "verified", "catalog": CATALOG})
        self.assertEqual(status, 200)
        cred = self._agent("verified-forge")
        self._signed(cred, "/agent/claim", {"role": "all", "teamId": "t001"})
        _, res = self._signed(cred, "/agent/challenge/reserve", {
            "skill": "recon_area", "params": {"roleContext": "scout"},
            "idempotencyKey": "v-res-3"})
        attempt = res["challenge"]["attemptId"]
        self._signed(cred, "/agent/challenge/bind", {
            "attemptId": attempt, "challengeId": "c-portal-jwt", "pointId": "t001"})
        self._signed(cred, "/agent/challenge/start", {"attemptId": attempt})
        _, result = self._signed(cred, "/agent/challenge/rpc", {
            "attemptId": attempt, "toolId": "http.get", "targetId": "t001",
            "arguments": {}, "idempotencyKey": "v-rpc-3",
            "expectedValue": DECOY_VALUE, "expectedFlagId": "flag03"})
        self.assertEqual(result["receipt"]["decision"], "PASS")
        self.assertEqual(result["receipt"]["expectedFlagId"], "flag02")
        self.assertNotIn("expectedValue", result["receipt"])
        binding = webapp.AGENT_MATCH["match"].challenge_bindings[attempt]
        self.assertEqual(binding["expectedFlagId"], "flag02")
        self.assertEqual(binding["expectedValue"], self.real_value)

    def test_collector_unreadable_target_stays_pending(self):
        """采集器读不到目标状态 → PENDING，不发奖，不抛异常给 Agent。"""
        self.docker.answers.clear()
        status, _ = self._req("POST", "/api/agent-match/start", {
            "seed": 14, "teams": 2, "executionMode": "verified", "catalog": CATALOG})
        self.assertEqual(status, 200)
        cred = self._agent("verified-pending")
        self._signed(cred, "/agent/claim", {"role": "all", "teamId": "t001"})
        _, res = self._signed(cred, "/agent/challenge/reserve", {
            "skill": "recon_area", "params": {"roleContext": "scout"},
            "idempotencyKey": "v-res-4"})
        attempt = res["challenge"]["attemptId"]
        self._signed(cred, "/agent/challenge/bind", {
            "attemptId": attempt, "challengeId": "c-portal-jwt", "pointId": "t001"})
        self._signed(cred, "/agent/challenge/start", {"attemptId": attempt})
        _, result = self._signed(cred, "/agent/challenge/rpc", {
            "attemptId": attempt, "toolId": "http.get", "targetId": "t001",
            "arguments": {}, "idempotencyKey": "v-rpc-4"})
        self.assertEqual(result["receipt"]["decision"], "PENDING")
        self.assertEqual(result["reward"]["amount"], 0)

    def test_runtime_rejects_missing_keys(self):
        with self.assertRaises(ValueError):
            VerifiedRuntime(RuntimeSettings(collector_key=b"", verifier_key=b"v"),
                            docker=self.docker, target_images={"t001": IMAGE})


if __name__ == "__main__":
    unittest.main()
