from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.tool_gateway import ExecutionPolicy, InMemoryRunner, ToolCatalog, ToolGateway


class TestToolCatalog(unittest.TestCase):
    def test_loads_read_only_manifest_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tools.json"
            path.write_text(
                '{"schemaVersion": 1, "tools": [{"id": "base.curl", '
                '"name": "curl", "direction": "base", "command": "curl", '
                '"target": "windows"}]}', encoding="utf-8")
            catalog = ToolCatalog(path)
            self.assertTrue(catalog.version.startswith("tools-"))
            self.assertTrue(catalog.fingerprint)
            self.assertEqual(catalog.resolve("base.curl")["command"], "curl")

    def test_rejects_path_and_shell_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tools.json"
            path.write_text(
                '{"schemaVersion": 1, "tools": [{"id": "bad", "name": "bad", '
                '"direction": "base", "command": "cmd /c whoami", "target": "windows"}]}',
                encoding="utf-8")
            with self.assertRaises(ValueError):
                ToolCatalog(path)


class TestToolGateway(unittest.TestCase):
    def setUp(self):
        self.catalog = ToolCatalog.from_dict({
            "schemaVersion": 1,
            "tools": [{"id": "base.curl", "name": "curl", "direction": "base",
                        "command": "curl", "target": "windows"}],
        })
        self.policy = ExecutionPolicy({
            "attempt-1": {
                "agentId": "agent-1", "teamId": "t001", "instanceId": "ins-1",
                "generation": 1, "allowedTools": ["base.curl"],
                "allowedTargets": ["target-1"], "maxCalls": 1,
                "maxOutputBytes": 100, "maxWallTimeMs": 1000,
            }
        })
        self.runner = InMemoryRunner()
        self.gateway = ToolGateway(self.catalog, self.policy, self.runner)

    def test_rpc_is_idempotent(self):
        request = {"attemptId": "attempt-1", "agentId": "agent-1", "teamId": "t001",
                   "instanceId": "ins-1", "generation": 1, "toolId": "base.curl",
                   "targetId": "target-1", "arguments": {"url": "https://example.test"},
                   "idempotencyKey": "rpc-1"}
        first = self.gateway.submit(request)
        second = self.gateway.submit(request)
        self.assertEqual(first["executionId"], second["executionId"])
        self.assertTrue(second["idempotent"])

    def test_rejects_unauthorized_tool_and_target(self):
        base = {"attemptId": "attempt-1", "agentId": "agent-1", "teamId": "t001",
                "instanceId": "ins-1", "generation": 1, "targetId": "target-1",
                "arguments": {}, "idempotencyKey": "rpc-2"}
        with self.assertRaises(PermissionError):
            self.gateway.submit({**base, "toolId": "base.nmap"})
        with self.assertRaises(PermissionError):
            self.gateway.submit({**base, "toolId": "base.curl", "targetId": "target-2"})

    def test_rejects_old_generation_and_cross_agent(self):
        request = {"attemptId": "attempt-1", "agentId": "agent-2", "teamId": "t001",
                   "instanceId": "ins-1", "generation": 1, "toolId": "base.curl",
                   "targetId": "target-1", "arguments": {}, "idempotencyKey": "rpc-3"}
        with self.assertRaises(PermissionError):
            self.gateway.submit(request)
        request["agentId"] = "agent-1"
        request["generation"] = 2
        with self.assertRaises(PermissionError):
            self.gateway.submit(request)

    def test_call_budget_is_enforced(self):
        base = {"attemptId": "attempt-1", "agentId": "agent-1", "teamId": "t001",
                "instanceId": "ins-1", "generation": 1, "toolId": "base.curl",
                "targetId": "target-1", "arguments": {}, "idempotencyKey": "rpc-4"}
        self.gateway.submit(base)
        with self.assertRaises(TimeoutError):
            self.gateway.submit({**base, "idempotencyKey": "rpc-5"})

    def test_poll_and_cancel_are_scoped(self):
        request = {"attemptId": "attempt-1", "agentId": "agent-1", "teamId": "t001",
                   "instanceId": "ins-1", "generation": 1, "toolId": "base.curl",
                   "targetId": "target-1", "arguments": {}, "idempotencyKey": "rpc-6"}
        created = self.gateway.submit(request)
        self.assertEqual(self.gateway.poll(created["executionId"], agent_id="agent-1",
                                           team_id="t001")["state"], "QUEUED")
        self.assertEqual(self.gateway.cancel(created["executionId"], agent_id="agent-1",
                                             team_id="t001")["state"], "CANCELLED")

    def test_execution_result_is_scoped_to_requesting_agent(self):
        request = {"attemptId": "attempt-1", "agentId": "agent-1", "teamId": "t001",
                   "instanceId": "ins-1", "generation": 1, "toolId": "base.curl",
                   "targetId": "target-1", "arguments": {}, "idempotencyKey": "rpc-scope"}
        created = self.gateway.submit(request)
        with self.assertRaises(PermissionError):
            self.gateway.poll(created["executionId"], agent_id="agent-2", team_id="t001")
        with self.assertRaises(PermissionError):
            self.gateway.cancel(created["executionId"], agent_id="agent-1", team_id="t002")

    def test_runner_response_does_not_expose_internal_request(self):
        request = {"attemptId": "attempt-1", "agentId": "agent-1", "teamId": "t001",
                   "instanceId": "ins-1", "generation": 1, "toolId": "base.curl",
                   "targetId": "target-1", "arguments": {"secret": "hidden"},
                   "idempotencyKey": "rpc-output"}
        created = self.gateway.submit(request)
        self.assertNotIn("request", created)


if __name__ == "__main__":
    unittest.main()
