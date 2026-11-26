from __future__ import annotations

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from engine.c3_verifier import EvidenceStore, ProtectedCollector, TrustedVerifier
from engine.c4_rewards import RewardLedger
from engine.c2_sandbox import DockerRunner, FakeDockerClient, TargetRunner
from engine import tool_gateway
from engine.tool_gateway import ExecutionPolicy, ToolCatalog, ToolGateway
from engine import config
from engine.agent import AgentMatch


class CompletedDocker(FakeDockerClient):
    def __init__(self, state="SUCCEEDED"):
        super().__init__()
        self.state = state
        self.calls = 0

    def execute(self, container_id, command, timeout, output_bytes):
        self.calls += 1
        return {"state": self.state, "output": "ok", "exitCode": 0}


class TestP0VerifiedClosure(unittest.TestCase):
    def setUp(self):
        self.context = {
            "matchId": "match-1", "attemptId": "attempt-1", "agentId": "agent-1",
            "teamId": "team-1", "instanceId": "instance-1", "generation": 1,
            "challengeId": "challenge-1", "challengeVersion": "v1", "stageId": "FINAL",
            "pointId": "p01",
        }
        self.catalog = ToolCatalog.from_dict({
            "schemaVersion": 1,
            "tools": [{"id": "challenge.check", "name": "check", "direction": "target",
                        "command": "check", "target": "windows"}],
        })
        self.policy = ExecutionPolicy({"attempt-1": {
            "agentId": "agent-1", "teamId": "team-1", "instanceId": "instance-1",
            "generation": 1, "allowedTools": ["challenge.check"],
            "allowedTargets": ["p01"], "maxCalls": 1, "maxOutputBytes": 100,
            "maxWallTimeMs": 1000,
        }})

    def runner(self, state="SUCCEEDED"):
        self.assertTrue(hasattr(tool_gateway, "DockerToolRunner"), "isolated tool adapter required")
        docker = CompletedDocker(state)
        image = "registry/test@sha256:abc"
        return tool_gateway.DockerToolRunner(self.catalog, DockerRunner(docker, {image}),
                                TargetRunner(docker, {"p01": image}))

    def test_failed_execution_invalidates_target_and_cancel_retries_cleanup(self):
        for state in ("FAILED", "TIMEOUT", "CLEANUP_FAILED"):
            runner = self.runner(state)
            request = {**self.context, "toolId": "challenge.check", "targetId": "p01",
                       "arguments": {}, "policy": self.policy.policies["attempt-1"]}
            first = runner.submit(request)
            with self.assertRaises(RuntimeError):
                runner.submit(request)
            runner.runner.docker.fail_remove = True
            self.assertEqual(runner.cancel(first["executionId"])["state"], "CLEANUP_FAILED")
            runner.runner.docker.fail_remove = False
            self.assertEqual(runner.cancel(first["executionId"])["state"], "CANCELLED")

    def test_agent_rotation_and_close_cleanup_owned_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            match = AgentMatch(config.load(), 7, 2, Path(tmp), execution_mode="verified")
            runner = self.runner()
            match.configure_tool_gateway(ToolGateway(self.catalog, ExecutionPolicy({}), runner,
                                                     mode="verified", verifier=SimpleNamespace(
                                                         current_generation=None)))
            owned = match.generations.open("team-1", "p01", "challenge-1")
            runner.target_runner.create("team-1", owned["instanceId"], "p01", 1)
            runner.target_runner.create("other-team", "foreign", "p01", 1)
            runner.runner.docker.fail_remove = True
            self.assertFalse(match.rotate_generation(owned["instanceId"])["ok"])
            self.assertEqual(match.generations.snapshot(owned["instanceId"])["generation"], 1)
            runner.runner.docker.fail_remove = False
            self.assertTrue(match.rotate_generation(owned["instanceId"])["ok"])
            self.assertEqual(runner.target_runner.targets[owned["instanceId"]].generation, 2)
            runner.runner.docker.fail_remove = True
            with self.assertRaises(RuntimeError):
                match.close()
            runner.runner.docker.fail_remove = False
            match.close()
            self.assertNotIn(owned["instanceId"], runner.target_runner.targets)
            self.assertIn("foreign", runner.target_runner.targets)

    def test_verified_submit_requires_verifier_and_never_uses_memory_runner(self):
        gateway = ToolGateway(self.catalog, self.policy, self.runner(), mode="verified")
        with self.assertRaises(PermissionError):
            gateway.submit({**self.context, "toolId": "challenge.check", "targetId": "p01",
                            "arguments": {}, "idempotencyKey": "rpc-1"})

    def test_verified_execution_verifies_evidence_and_grants_once(self):
        store = EvidenceStore()
        collector = ProtectedCollector(lambda request: {"sample": "pass"},
                                        {"collector-1": b"collector-secret"},
                                        "collector-1", "pc-1")
        verifier = TrustedVerifier(store, {"verifier-1": "verifier-secret"}, "verifier-1",
                                   "vf-1", current_generation=lambda instance: 1,
                                   collector_keys={"collector-1": b"collector-secret"})
        with tempfile.TemporaryDirectory() as tmp, closing(RewardLedger(
                Path(tmp) / "rewards.sqlite3", current_generation=lambda instance: 1)) as ledger:
            gateway = ToolGateway(self.catalog, self.policy, self.runner(), mode="verified",
                                  evidence_store=store, collector=collector,
                                  verifier=verifier, reward_ledger=ledger)
            request = {**self.context, "toolId": "challenge.check", "targetId": "p01",
                       "arguments": {}, "idempotencyKey": "rpc-2"}
            first = gateway.submit(request)
            second = gateway.submit(request)
            self.assertEqual(first["executionId"], second["executionId"])
            self.assertEqual(first["receipt"]["decision"], "PASS")
            self.assertEqual(first["reward"]["amount"], 1)
            self.assertEqual(second["reward"], first["reward"])
            self.assertEqual(ledger.balance("team-1"), 1)

    def test_verified_timeout_does_not_grant_reward(self):
        store = EvidenceStore()
        collector = ProtectedCollector(lambda request: {"sample": "pass"},
                                        {"collector-1": b"collector-secret"},
                                        "collector-1", "pc-1")
        verifier = TrustedVerifier(store, {"verifier-1": "verifier-secret"}, "verifier-1",
                                   "vf-1", current_generation=lambda instance: 1,
                                   collector_keys={"collector-1": b"collector-secret"})
        with tempfile.TemporaryDirectory() as tmp, closing(RewardLedger(
                Path(tmp) / "rewards.sqlite3", current_generation=lambda instance: 1)) as ledger:
            gateway = ToolGateway(self.catalog, self.policy, self.runner("TIMEOUT"),
                                  mode="verified", evidence_store=store, collector=collector,
                                  verifier=verifier, reward_ledger=ledger)
            result = gateway.submit({**self.context, "toolId": "challenge.check", "targetId": "p01",
                                     "arguments": {}, "idempotencyKey": "rpc-3"})
            self.assertNotEqual(result["receipt"]["decision"], "PASS")
            self.assertEqual(result["reward"]["amount"], 0)
            self.assertEqual(ledger.balance("team-1"), 0)

    def test_verified_old_generation_is_rejected_before_execution(self):
        runner = self.runner()
        gateway = ToolGateway(self.catalog, self.policy, runner, mode="verified",
                              evidence_store=EvidenceStore(),
                              collector=ProtectedCollector(lambda request: {"sample": "pass"},
                                                          {"collector-1": b"collector-secret"},
                                                          "collector-1", "pc-1"),
                              verifier=TrustedVerifier(EvidenceStore(),
                                                       {"verifier-1": "verifier-secret"},
                                                       "verifier-1", "vf-1",
                                                       current_generation=lambda instance: 2),
                              reward_ledger=None)
        with self.assertRaises(PermissionError):
            gateway.submit({**self.context, "toolId": "challenge.check", "targetId": "p01",
                            "generation": 2, "arguments": {}, "idempotencyKey": "rpc-4"})
        self.assertEqual(runner.runner.docker.calls, 0)

    def test_verified_match_without_runtime_never_returns_fixed_pass(self):
        match = AgentMatch(config.load(), 7, 2, execution_mode="verified")
        try:
            team = match.st.teams["t001"]
            attempt = match.quota.reserve(team_id=team.id, agent_id=team.agents["scout"].id,
                                          skill="recon_area", cost=1,
                                          idempotency_key="reserve", request_digest="digest")
            result = match.start_challenge(attempt["attemptId"])
            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "503_VERIFIED_RUNTIME")
        finally:
            match.close()

    def test_invalid_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            AgentMatch(config.load(), 7, 2, execution_mode="verifed")

    def test_forged_collector_and_failed_execution_cannot_pass(self):
        for state in ("SUCCEEDED", "TIMEOUT", "FAILED"):
            store = EvidenceStore()
            store.add({**self.context, "evidenceType": "protected_target_state",
                       "signature": "forged", "payloadDigest": "forged",
                       "observedState": {"sample": "pass"}})
            store.add({**self.context, "evidenceType": "tool_execution", "sourceId": "exec-1",
                       "payload": {"status": state}})
            verifier = TrustedVerifier(store, {"v": "key"}, "v", "1", lambda instance: 1)
            result = verifier.verify({**self.context, "executionIds": ["exec-1"]}, caller="v")
            self.assertNotEqual(result["decision"], "PASS")

    def test_verified_rejects_host_runner(self):
        with self.assertRaises(PermissionError):
            ToolGateway(self.catalog, self.policy, tool_gateway.SubprocessRunner(self.catalog),
                        mode="verified")

    def test_agent_rpc_closure_uses_server_context_and_rejects_rotated_replay(self):
        with tempfile.TemporaryDirectory() as tmp, closing(AgentMatch(
                config.load(), 7, 2, Path(tmp), execution_mode="verified")) as match:
            store = EvidenceStore()
            collector = ProtectedCollector(lambda request: {"sample": "pass"},
                                            {"collector-1": b"collector-secret"}, "collector-1", "1")
            verifier = TrustedVerifier(store, {"v": "key"}, "v", "1", lambda instance: 1,
                                       collector_keys=collector.keys)
            gateway = ToolGateway(self.catalog, ExecutionPolicy({}), self.runner(),
                                  mode="verified", evidence_store=store,
                                  collector=collector, verifier=verifier)
            match.configure_tool_gateway(gateway)
            match.attach_catalog({"challengeVersion": "v1", "challenges": [{
                "challengeId": "challenge-1", "star": 1, "stages": ["FINAL"],
                "allowedTools": ["challenge.check"], "allowedTargets": ["p01"],
                "maxCalls": 1, "maxOutputBytes": 100, "maxWallTimeMs": 1000}]})
            team = match.st.teams["t001"]
            ident = SimpleNamespace(agent_id="agent-1", team_id=team.id, role="all")
            attempt = match.quota.reserve(team_id=team.id, agent_id=team.agents["scout"].id,
                                          skill="recon_area", cost=1,
                                          idempotency_key="reserve", request_digest="digest")["attemptId"]
            match.bind_challenge_for(ident, attempt, "challenge-1", "p01")
            self.assertTrue(match.start_challenge(attempt)["ok"])
            self.assertIsNone(match.challenge_service.poll_attempt(attempt))
            request = {"attemptId": attempt, "toolId": "challenge.check", "targetId": "p01",
                       "arguments": {}, "idempotencyKey": "rpc", "teamId": "attacker",
                       "matchId": "forged", "stageId": "forged"}
            result = match.tool_submit(ident, request)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["receipt"]["matchId"], match.match_id)
            self.assertEqual(result["receipt"]["teamId"], team.id)
            self.assertEqual(match.poll_challenge_for(ident, attempt)["challenge"]["state"], "PASS")
            match.rotate_generation(result["receipt"]["instanceId"])
            self.assertEqual(match.tool_submit(ident, request)["code"], "409_GENERATION")

    def test_verifier_does_not_accept_forged_pass_receipt(self):
        verifier = TrustedVerifier(EvidenceStore(), {"v": "key"}, "v", "1", lambda instance: 1)
        self.assertFalse(verifier.accept({**self.context, "decision": "PASS", "verifierId": "v"}))

    def test_cached_rpc_rejects_old_generation(self):
        generation = [1]
        store = EvidenceStore()
        collector = ProtectedCollector(lambda request: {"sample": "pass"},
                                        {"c": b"key"}, "c", "1")
        verifier = TrustedVerifier(store, {"v": "key"}, "v", "1", lambda instance: generation[0],
                                   collector_keys=collector.keys)
        gateway = ToolGateway(self.catalog, self.policy, self.runner(), mode="verified",
                              evidence_store=store, collector=collector, verifier=verifier)
        request = {**self.context, "toolId": "challenge.check", "targetId": "p01",
                   "arguments": {}, "idempotencyKey": "replay"}
        gateway.submit(request)
        generation[0] = 2
        with self.assertRaises(PermissionError):
            gateway.submit(request)

    def test_web_verified_runtime_missing_is_explicit(self):
        from engine import webapp
        with closing(AgentMatch(config.load(), 7, 2, execution_mode="verified")) as match:
            self.assertTrue(hasattr(webapp, "configure_match_execution"))
            with self.assertRaises(ValueError):
                webapp.configure_match_execution(match)

    def test_target_binding_mismatch_rejected(self):
        runner = self.runner()
        runner.target_runner.create("other-team", "instance-1", "p01", 1)
        with self.assertRaises(PermissionError):
            runner.submit({**self.context, "toolId": "challenge.check", "targetId": "p01",
                           "arguments": {}, "policy": self.policy.policies["attempt-1"]})
        self.assertEqual(runner.runner.docker.calls, 0)

    def test_collector_failure_cannot_repeat_execution(self):
        def unavailable(request):
            raise RuntimeError("collector unavailable")
        store = EvidenceStore()
        collector = ProtectedCollector(unavailable, {"c": b"key"}, "c", "1")
        verifier = TrustedVerifier(store, {"v": "key"}, "v", "1", lambda instance: 1,
                                   collector_keys=collector.keys)
        runner = self.runner()
        gateway = ToolGateway(self.catalog, self.policy, runner, mode="verified",
                              evidence_store=store, collector=collector, verifier=verifier)
        request = {**self.context, "toolId": "challenge.check", "targetId": "p01",
                   "arguments": {}, "idempotencyKey": "collector-error"}
        first = gateway.submit(request)
        second = gateway.submit(request)
        self.assertEqual(first["executionId"], second["executionId"])
        self.assertFalse(first["ok"])
        self.assertNotIn("reward", first)
        self.assertEqual(runner.runner.docker.calls, 1)

    def test_reward_requires_valid_receipt_when_validator_configured(self):
        with closing(RewardLedger(":memory:", lambda instance: 1,
                                  receipt_validator=lambda receipt: False)) as ledger:
            with self.assertRaises(PermissionError):
                ledger.settle({**self.context, "receiptId": "forged", "decision": "PASS",
                               "verifierId": "v"}, idempotency_key="forged", principal="v")
            self.assertEqual(ledger.balance("team-1"), 0)

    def test_verified_multistage_catalog_rejected(self):
        with closing(AgentMatch(config.load(), 7, 2, execution_mode="verified")) as match:
            result = match.attach_catalog({"challengeVersion": "v1", "challenges": [{
                "challengeId": "multi", "star": 2, "stages": ["S01", "FINAL"]}]})
            self.assertFalse(result["ok"])

    def test_empty_protected_state_cannot_pass(self):
        store = EvidenceStore()
        collector = ProtectedCollector(lambda request: {}, {"c": b"key"}, "c", "1")
        store.add(collector.collect(self.context))
        store.add({**self.context, "evidenceType": "tool_execution", "sourceId": "exec-1",
                   "payload": {"status": "SUCCEEDED"}})
        verifier = TrustedVerifier(store, {"v": "key"}, "v", "1", lambda instance: 1,
                                   collector_keys=collector.keys)
        self.assertNotEqual(verifier.verify({**self.context, "executionIds": ["exec-1"]},
                                            caller="v")["decision"], "PASS")

    def test_docker_runner_rejects_unvalidated_arguments_before_target_creation(self):
        for arguments in ({"option": "--exec=/bin/sh"}, ["-c", "id"], "id"):
            with self.subTest(arguments=arguments):
                runner = self.runner()
                with self.assertRaises(PermissionError):
                    runner.submit({**self.context, "toolId": "challenge.check", "targetId": "p01",
                                   "arguments": arguments,
                                   "policy": self.policy.policies["attempt-1"]})
                self.assertEqual(runner.runner.docker.calls, 0)
                self.assertEqual(runner.target_runner.targets, {})

    def test_verified_health_requires_store_and_explicit_collector_trust(self):
        for store_missing, trusted_key in ((True, b"key"), (False, None), (False, b"other")):
            with self.subTest(store_missing=store_missing, trusted_key=trusted_key):
                store = EvidenceStore()
                collector = ProtectedCollector(lambda request: {"sample": "pass"},
                                                {"c": b"key"}, "c", "1")
                verifier = TrustedVerifier(store, {"v": "key"}, "v", "1", lambda instance: 1,
                                           collector_keys={"c": trusted_key} if trusted_key else {})
                gateway = ToolGateway(self.catalog, self.policy, self.runner(), mode="verified",
                                      evidence_store=None if store_missing else store,
                                      collector=collector, verifier=verifier)
                self.assertFalse(gateway.health()["verifiedEligible"])


if __name__ == "__main__":
    unittest.main()
