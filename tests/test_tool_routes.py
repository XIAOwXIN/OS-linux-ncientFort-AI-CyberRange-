from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine import agent as agent_mod, config
from engine.tool_gateway import ExecutionPolicy, InMemoryRunner, ToolCatalog, ToolGateway


class TestToolRouteModel(unittest.TestCase):
    def test_agent_match_can_configure_tool_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            match = agent_mod.AgentMatch(config.load(), 7, 2, Path(tmp))
            try:
                catalog = ToolCatalog.from_dict({
                    "schemaVersion": 1,
                    "tools": [{"id": "base.curl", "name": "curl",
                                "direction": "base", "command": "curl", "target": "windows"}],
                })
                gateway = ToolGateway(catalog, ExecutionPolicy({}), InMemoryRunner())
                match.configure_tool_gateway(gateway)
                self.assertEqual(match.tool_catalog()["version"], catalog.version)
                self.assertFalse(match.tool_health()["verifiedEligible"])
            finally:
                match.close()

    def test_bind_and_poll_require_attempt_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            match = agent_mod.AgentMatch(config.load(), 7, 2, Path(tmp))
            try:
                team = match.st.teams["t001"]
                agent = team.agents["scout"]
                match.quota.reset_tick(1)
                view = match.quota.reserve(team_id=team.id, agent_id=agent.id,
                                           skill="recon_area", cost=1,
                                           idempotency_key="owner-test", request_digest="owner")
                self.assertEqual(match.bind_challenge(view["attemptId"], "c-missing",
                                                      point_id="p12", agent_id="other")["code"],
                                 "404_ATTEMPT")
            finally:
                match.close()


if __name__ == "__main__":
    unittest.main()
