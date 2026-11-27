"""#2 奖励映射沙盘积分：RewardLedger 发奖 → 沙盘积分 + 据点占领。

风险：
1. 账本发奖但沙盘无感知：verified PASS 后 score/owner 不变。
2. 同一奖励重复映射（重复 RPC / 重放）导致重复计分或重复占点。
3. Agent 通过 RPC 选择任意 pointId/targetId 把奖励映射到别的点或靶机。
4. 占点已达上限或有主据点被强行易主。
5. FAIL/PENDING 不发奖也不映射。

失败响应：检查 actions.apply_verified_capture、AgentMatch.apply_verified_reward、
ToolGateway._verified_result 的 reward_hook 调用条件、bind_challenge 的目标收敛。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine import awd, config
from engine.agent import AgentMatch
from engine.c2_sandbox import DockerRunner, FakeDockerClient, TargetRunner
from engine.c3_verifier import EvidenceStore, ProtectedCollector, TrustedVerifier
from engine.c4_rewards import RewardLedger
from engine.tool_gateway import DockerToolRunner, ExecutionPolicy, ToolCatalog, ToolGateway
from engine.verified_runtime import TargetStateProvider

IMAGE = "registry/l1-portal@sha256:" + "b" * 64


class AnswerDocker(FakeDockerClient):
    def __init__(self, answers):
        super().__init__()
        self.answers = answers
        self.execs = []

    def execute(self, container_id, command, timeout, output_bytes):
        self.execs.append(list(command))
        if command[:1] == ["cat"]:
            name = command[1].rsplit("/", 1)[-1]
            if name in self.answers:
                return {"state": "SUCCEEDED", "output": self.answers[name] + "\n", "exitCode": 0}
            return {"state": "FAILED", "output": "", "exitCode": 1}
        return {"state": "SUCCEEDED", "output": "ok", "exitCode": 0}


CATALOG = {
    "challengeVersion": "cv-map-01",
    "challenges": [{
        "challengeId": "c-portal", "star": 1, "stages": ["FINAL"],
        "flagId": "flag02", "targetId": "t001-portal", "score": 25,
        "allowedTools": ["http.get"], "maxCalls": 3,
        "maxOutputBytes": 256, "maxWallTimeMs": 2000,
    }],
}


class TestRewardMapsToSandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._store = awd.STORE
        awd.STORE = awd.AwdStore(self.root / "awd.json")
        awd.STORE.start(["t001", "t002"], [{"flag": "flag02", "layer": 1, "score": 200}])
        self.value = awd.STORE.data["flags"]["t001"]["1:flag02"]["value"]
        self.docker = AnswerDocker({"flag02": self.value})
        self.cfg = config.load()
        self.matches: list[AgentMatch] = []

    def tearDown(self):
        for match in self.matches:
            try:
                match.close()
            except Exception:
                pass
        awd.STORE = self._store
        self.tmp.cleanup()

    def _match(self, catalog=None):
        match = AgentMatch(self.cfg, 7, 2, self.root / ("m" + str(len(list(self.root.iterdir())))),
                           execution_mode="verified")
        match.attach_catalog(catalog or CATALOG)
        catalog_tools = ToolCatalog.from_dict({
            "schemaVersion": 1,
            "tools": [{"id": "http.get", "command": "python3", "target": "linux",
                       "runsOn": "container"}]})
        store = EvidenceStore()
        verifier = TrustedVerifier(store, {"v": "key"}, "v", "1",
                                   current_generation=lambda i: match.generations.snapshot(i)["generation"],
                                   collector_keys={"c": b"key"})
        self.docker_runner = DockerRunner(self.docker, {IMAGE})
        self.target_runner = TargetRunner(self.docker, {"t001-portal": IMAGE},
                                          {"t001-portal": {"kind": "service"}})
        runner = DockerToolRunner(catalog_tools, self.docker_runner, self.target_runner)
        collector = ProtectedCollector(TargetStateProvider(self.docker, self.target_runner),
                                       {"c": b"key"}, "c", "1")
        ledger = RewardLedger(self.root / f"r{len(list(self.root.iterdir()))}.sqlite3",
                              current_generation=lambda i: match.generations.snapshot(i)["generation"])
        gateway = ToolGateway(catalog_tools, ExecutionPolicy({}), runner, mode="verified",
                              evidence_store=store, collector=collector, verifier=verifier,
                              reward_ledger=ledger)
        gateway.reward_hook = match.apply_verified_reward
        gateway.close = lambda: (store.close(), verifier.close(), ledger.close())
        match.configure_tool_gateway(gateway)
        self.matches.append(match)
        return match

    @staticmethod
    def _ident(match):
        from types import SimpleNamespace
        team = match.st.teams["t001"]
        return SimpleNamespace(agent_id=team.agents["scout"].id, team_id=team.id, role="all")

    def _bound(self, match, point_id="p09"):
        team = match.st.teams["t001"]
        attempt = match.quota.reserve(team_id=team.id, agent_id=team.agents["scout"].id,
                                      skill="recon_area", cost=1, idempotency_key="k",
                                      request_digest="d")["attemptId"]
        bound = match.bind_challenge(attempt, "c-portal", point_id=point_id,
                                     team_id=team.id, agent_id=team.agents["scout"].id)
        self.assertTrue(bound["ok"], bound)
        self.assertTrue(match.start_challenge(attempt)["ok"])
        return attempt, bound["challenge"]

    @staticmethod
    def _events(match, kind):
        return [e for e in match.store.events if e.type == kind]

    def test_pass_grants_score_and_captures_point_once(self):
        match = self._match()
        attempt, binding = self._bound(match)
        before = match.st.teams["t001"].score
        result = match.tool_submit(self._ident(match), {
            "attemptId": attempt, "toolId": "http.get", "targetId": "t001-portal",
            "arguments": {}, "idempotencyKey": "rpc-1"})
        self.assertEqual(result["receipt"]["decision"], "PASS", result)
        team = match.st.teams["t001"]
        p09 = match.st.points["p09"]
        self.assertEqual(p09.owner, "t001", "verified PASS 应占领绑定的地图点")
        self.assertEqual(team.score, before + 25)
        self.assertTrue(self._events(match, "VERIFIED_CAPTURE_APPLIED"))
        self.assertTrue(self._events(match, "POINT_STATE_CHANGED"))
        applied = self._events(match, "VERIFIED_CAPTURE_APPLIED")[0]
        self.assertEqual(applied.payload["rewardId"], result["reward"]["rewardId"])
        self.assertEqual(applied.payload["receiptId"], result["receipt"]["receiptId"])
        self.assertTrue(applied.payload["captured"])
        snap = match.snapshot()
        self.assertEqual(snap["verifiedRewards"][0]["captured"], True)
        # 同键重放：不重复执行、不重复发奖、不重复计分/占点
        again = match.tool_submit(self._ident(match), {
            "attemptId": attempt, "toolId": "http.get", "targetId": "t001-portal",
            "arguments": {}, "idempotencyKey": "rpc-1"})
        self.assertEqual(again["reward"]["rewardId"], result["reward"]["rewardId"])
        self.assertEqual(team.score, before + 25)
        self.assertEqual(len(self._events(match, "VERIFIED_CAPTURE_APPLIED")), 1)
        # 账本余额也是 1，沙盘分数与账本一致
        self.assertEqual(match.tool_gateway.reward_ledger.balance("t001"), 1)

    def test_fail_or_pending_does_not_touch_sandbox(self):
        match = self._match()
        attempt, _ = self._bound(match)
        self.docker.answers["flag02"] = "flag{decoy}"
        result = match.tool_submit(self._ident(match), {
            "attemptId": attempt, "toolId": "http.get", "targetId": "t001-portal",
            "arguments": {}, "idempotencyKey": "rpc-f"})
        self.assertEqual(result["receipt"]["decision"], "FAIL")
        self.assertEqual(result["reward"]["amount"], 0)
        self.assertIsNone(match.st.points["p09"].owner)
        self.assertEqual(match.st.teams["t001"].score, 0)
        self.assertEqual(match.snapshot()["verifiedRewards"], [])
        # 采集器仍要读取真实目标才能作 FAIL 判定，但不得发奖/映射
        self.assertEqual(len(self.docker.execs), 2)

    def test_owned_or_capped_point_scores_without_transfer(self):
        match = self._match()
        match.st.points["p09"].owner = "t002"
        attempt, _ = self._bound(match)
        result = match.tool_submit(self._ident(match), {
            "attemptId": attempt, "toolId": "http.get", "targetId": "t001-portal",
            "arguments": {}, "idempotencyKey": "rpc-o"})
        self.assertEqual(result["receipt"]["decision"], "PASS")
        self.assertEqual(match.st.points["p09"].owner, "t002", "他人据点不得被奖励强行易主")
        self.assertEqual(match.st.teams["t001"].score, 25)
        applied = self._events(match, "VERIFIED_CAPTURE_APPLIED")[0]
        self.assertEqual(applied.payload["cause"], "owned_by_other")
        self.assertFalse(applied.payload["captured"])

    def test_agent_cannot_redirect_target_or_point(self):
        match = self._match()
        attempt, _ = self._bound(match, point_id="p09")
        # Agent 在 RPC 里把 targetId 换成别的靶机：服务端按目录覆盖，策略只放行目录靶机
        result = match.tool_submit(self._ident(match), {
            "attemptId": attempt, "toolId": "http.get", "targetId": "other-portal",
            "pointId": "p00", "arguments": {}, "idempotencyKey": "rpc-r"})
        self.assertEqual(result["receipt"]["decision"], "PASS", result)
        self.assertEqual(match.st.points["p09"].owner, "t001", "占点只能是绑定的 pointId")
        self.assertIsNone(match.st.points["p00"].owner)
        self.assertEqual(self.target_runner.targets[result["instanceId"]].target_id, "t001-portal")

    def test_simulation_mode_rejects_reward_mapping(self):
        match = AgentMatch(self.cfg, 7, 2, self.root / "sim")
        self.matches.append(match)
        out = match.apply_verified_reward({"receiptId": "r"}, {"rewardId": "rw"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "409_MODE")


if __name__ == "__main__":
    unittest.main()
