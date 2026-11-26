"""真实漏洞裁判链路回归测试。

风险：
1. 工具目录硬编码 windows，Linux 靶场镜像无法注册工具，verified 开局必失败。
2. 目标容器用 shell 循环覆盖镜像 CMD，portal/broker 等真实服务根本不启动。
3. 验证器只认 sample pass/fail，无法判定「Agent 真的取到了正确 flag」。

失败响应：检查 ToolCatalog 的 runsOn/target 校验、TargetRunner 的 target_profiles、
TrustedVerifier 的 expectedValue 分支；不要用 sample 布尔值冒充真实判定。
"""
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from engine.c2_sandbox import DockerRunner, FakeDockerClient, SandboxSpec, TargetRunner
from engine.c3_verifier import EvidenceStore, ProtectedCollector, TrustedVerifier
from engine.c4_rewards import RewardLedger
from engine.tool_gateway import ExecutionPolicy, ToolCatalog
from engine import tool_gateway

IMAGE = "registry/l1-portal@sha256:" + "a" * 64


class LinuxCatalogTest(unittest.TestCase):
    def test_linux_target_tool_is_accepted(self):
        catalog = ToolCatalog.from_dict({
            "schemaVersion": 1,
            "tools": [{"id": "http.get", "name": "get", "direction": "target",
                       "command": "python3", "target": "linux",
                       "runsOn": "container"}],
        })
        self.assertEqual(catalog.resolve("http.get")["target"], "linux")

    def test_missing_runs_on_defaults_to_container(self):
        """runsOn 缺省为 container，verified 模式只允许容器执行，不放宽安全边界。"""
        catalog = ToolCatalog.from_dict({
            "schemaVersion": 1,
            "tools": [{"id": "http.get", "command": "python3", "target": "linux"}],
        })
        self.assertEqual(catalog.resolve("http.get")["runsOn"], "container")

    def test_unknown_target_platform_is_rejected(self):
        with self.assertRaises(ValueError):
            ToolCatalog.from_dict({
                "schemaVersion": 1,
                "tools": [{"id": "http.get", "command": "python3",
                           "target": "solaris", "runsOn": "container"}],
            })

    def test_host_only_tool_cannot_declare_linux_target(self):
        """runsOn=host 表示工具必须跑在宿主，不能伪装成容器内 Linux 目标工具。"""
        with self.assertRaises(ValueError):
            ToolCatalog.from_dict({
                "schemaVersion": 1,
                "tools": [{"id": "nmap.scan", "command": "nmap",
                           "target": "linux", "runsOn": "host"}],
            })


class TargetProfileTest(unittest.TestCase):
    def _runner(self, profiles=None):
        return TargetRunner(FakeDockerClient(), {"p01": IMAGE}, target_profiles=profiles or {})

    def test_target_without_profile_keeps_default_shell(self):
        runner = self._runner()
        runner.create("team-1", "inst-1", "p01", 1)
        spec = runner.docker.containers[runner.targets["inst-1"].container_id]["spec"]
        self.assertEqual(spec.command, ["/bin/sh", "-c",
                                        "while :; do sleep 3600; done"])
        self.assertFalse(spec.use_image_cmd)

    def test_service_profile_uses_image_command(self):
        """真实靶场服务（portal/broker）必须用镜像自带 CMD，否则服务不启动。"""
        runner = self._runner({"p01": {"kind": "service"}})
        runner.create("team-1", "inst-1", "p01", 1)
        spec = runner.docker.containers[runner.targets["inst-1"].container_id]["spec"]
        self.assertTrue(spec.use_image_cmd)
        self.assertEqual(spec.command, [])

    def test_reset_honours_service_profile(self):
        runner = self._runner({"p01": {"kind": "service"}})
        runner.create("team-1", "inst-1", "p01", 1)
        old = runner.targets["inst-1"].container_id
        runner.reset("inst-1", 2)
        new = runner.targets["inst-1"].container_id
        spec = runner.docker.containers[new]["spec"]
        self.assertNotEqual(old, new)
        self.assertTrue(spec.use_image_cmd)

    def test_spec_rejects_use_image_cmd_with_explicit_command(self):
        with self.assertRaises(ValueError):
            SandboxSpec(image=IMAGE, container_name="c", command=["/bin/true"],
                        use_image_cmd=True)


class ExpectedValueVerdictTest(unittest.TestCase):
    """采集器必须上报 capturedValue，验证器比对 expectedValue，而不是 sample 布尔。"""

    def setUp(self):
        self.context = {
            "matchId": "m", "attemptId": "a", "agentId": "ag", "teamId": "t1",
            "instanceId": "i1", "generation": 1, "challengeId": "c",
            "challengeVersion": "v1", "stageId": "FINAL",
            "expectedValue": "flag{real-target-value}",
        }

    def _verify(self, observed):
        store = EvidenceStore()
        collector = ProtectedCollector(lambda request: observed,
                                       {"col-1": b"secret"},
                                       "col-1", "pc-1")
        store.add(collector.collect({**self.context,
                                     "evidenceType": "protected_target_state"}))
        store.add({"evidenceId": "exec-1", "evidenceType": "tool_execution",
                   **self.context, "sourceId": "exec-1",
                   "payload": {"status": "SUCCEEDED"}})
        verifier = TrustedVerifier(store, {"verifier-1": "v-secret"}, "verifier-1",
                                   "vf-1", current_generation=lambda i: 1,
                                   collector_keys={"col-1": b"secret"})
        return verifier.verify({**self.context, "executionIds": ["exec-1"]},
                               caller="verifier-1")

    def test_matching_captured_value_passes(self):
        receipt = self._verify({"capturedValue": "flag{real-target-value}"})
        self.assertEqual(receipt["decision"], "PASS")

    def test_wrong_captured_value_fails(self):
        receipt = self._verify({"capturedValue": "flag{wrong}"})
        self.assertEqual(receipt["decision"], "FAIL")

    def test_missing_captured_value_stays_pending(self):
        receipt = self._verify({"sample": "pass"})
        self.assertEqual(receipt["decision"], "PENDING")

    def test_legacy_sample_path_still_works(self):
        """未声明 expectedValue 时保留原有 sample 判定，不破坏既有对局。"""
        context = {k: v for k, v in self.context.items() if k != "expectedValue"}
        store = EvidenceStore()
        collector = ProtectedCollector(lambda request: {"sample": "pass"},
                                       {"col-1": b"secret"}, "col-1", "pc-1")
        store.add(collector.collect({**context, "evidenceType": "protected_target_state"}))
        store.add({"evidenceId": "exec-1", "evidenceType": "tool_execution",
                   **context, "sourceId": "exec-1",
                   "payload": {"status": "SUCCEEDED"}})
        verifier = TrustedVerifier(store, {"verifier-1": "v-secret"}, "verifier-1",
                                   "vf-1", current_generation=lambda i: 1,
                                   collector_keys={"col-1": b"secret"})
        receipt = verifier.verify({**context, "executionIds": ["exec-1"]},
                                  caller="verifier-1")
        self.assertEqual(receipt["decision"], "PASS")


class LinuxVerifiedClosureTest(unittest.TestCase):
    def test_linux_tool_reaches_verifier_and_grants_reward(self):
        catalog = ToolCatalog.from_dict({
            "schemaVersion": 1,
            "tools": [{"id": "http.get", "command": "python3", "target": "linux",
                       "runsOn": "container"}],
        })
        policy = ExecutionPolicy({"a": {
            "agentId": "ag", "teamId": "t1", "instanceId": "i1", "generation": 1,
            "allowedTools": ["http.get"], "allowedTargets": ["p01"],
            "maxCalls": 1, "maxOutputBytes": 100, "maxWallTimeMs": 1000,
        }})
        docker = FakeDockerClient()
        docker.execute = lambda *a, **k: {"state": "SUCCEEDED", "output": "ok", "exitCode": 0}
        runner = tool_gateway.DockerToolRunner(
            catalog, DockerRunner(docker, {IMAGE}),
            TargetRunner(docker, {"p01": IMAGE}, target_profiles={"p01": {"kind": "service"}}))
        store = EvidenceStore()
        collector = ProtectedCollector(lambda request: {"capturedValue": "flag{x}"},
                                       {"col-1": b"secret"}, "col-1", "pc-1")
        verifier = TrustedVerifier(store, {"verifier-1": "v-secret"}, "verifier-1",
                                   "vf-1", current_generation=lambda i: 1,
                                   collector_keys={"col-1": b"secret"})
        with tempfile.TemporaryDirectory() as tmp, closing(RewardLedger(
                Path(tmp) / "r.sqlite3", current_generation=lambda i: 1)) as ledger:
            gateway = tool_gateway.ToolGateway(
                catalog, policy, runner, mode="verified", evidence_store=store,
                collector=collector, verifier=verifier, reward_ledger=ledger)
            request = {"matchId": "m", "attemptId": "a", "agentId": "ag",
                       "teamId": "t1", "instanceId": "i1", "generation": 1,
                       "challengeId": "c", "challengeVersion": "v1", "stageId": "FINAL",
                       "expectedValue": "flag{x}", "toolId": "http.get",
                       "targetId": "p01", "arguments": {}, "idempotencyKey": "k1"}
            result = gateway.submit(request)
            self.assertEqual(result["receipt"]["decision"], "PASS")
            self.assertEqual(result["reward"]["amount"], 1)


if __name__ == "__main__":
    unittest.main()
