"""管理台真实 Agent 开局：创建对局、四队就绪态与作战书冻结门禁。"""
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
from engine.playbook import PlaybookStore


def _sign(secret: str, method: str, path: str, ts: str, nonce: str) -> str:
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


class TestAgentConsoleAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        self._registry = webapp.AGENT_REGISTRY
        self._limiters = (webapp.RATE_REGISTER, webapp.RATE_AGENT, webapp.RATE_START)
        webapp.RUNS = Path(self.tmp.name)
        webapp.CURRENT["run"] = None
        webapp.AGENT_MATCH["match"] = None
        webapp.AGENT_REGISTRY = webapp.AgentRegistry(Path(self.tmp.name) / "agents.json")
        webapp.RATE_REGISTER = webapp.RateLimiter(50, 3600.0)
        webapp.RATE_AGENT = webapp.RateLimiter(6000, 60.0)
        webapp.RATE_START = webapp.RateLimiter(60, 60.0)
        self.playbooks = PlaybookStore(Path(self.tmp.name) / "playbooks.sqlite3")
        self._playbooks = webapp.PLAYBOOKS
        webapp.PLAYBOOKS = self.playbooks
        self._admin_token = webapp.ADMIN_TOKEN
        webapp.ADMIN_TOKEN = "console-admin"
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        webapp._close_agent_match("test_teardown")
        self.httpd.shutdown()
        self.httpd.server_close()
        webapp.RUNS = self._runs
        webapp.AGENT_REGISTRY = self._registry
        webapp.AGENT_MATCH["match"] = None
        webapp.PLAYBOOKS = self._playbooks
        webapp.ADMIN_TOKEN = self._admin_token
        webapp.RATE_REGISTER, webapp.RATE_AGENT, webapp.RATE_START = self._limiters
        self.playbooks.close()
        self.tmp.cleanup()

    def _req(self, method, path, body=None, headers=None):
        data = json.dumps(body if body is not None else {}).encode("utf-8")
        head = {"Content-Type": "application/json"}
        head.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, headers=head, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()
            return exc.code, payload

    def _admin(self, method, path, body=None):
        return self._req(method, path, body, {"X-Admin-Token": "console-admin"})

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

    def _register(self, player: str) -> dict:
        self._seq = getattr(self, "_seq", 0) + 1
        _, cred = self._req("POST", "/agent/register", {
            "model_group": "deepseek", "model_name": "deepseek-chat",
            "model_url": "https://api.deepseek.com/v1", "player_name": player,
        }, {"X-Device-Id": f"console-dev-{self._seq}"})
        _, challenge = self._signed("/agent/model/challenge", cred, {})
        self._signed("/agent/model/verify", cred, {
            "nonce": challenge["nonce"],
            "answer": attestation_answer(challenge["nonce"]),
        })
        return cred

    def _claim_all(self, count: int = 4):
        for i in range(count):
            cred = self._register(f"就绪{i}")
            _, claimed = self._signed("/agent/claim", cred, {"role": "all"})
            self.assertTrue(claimed["ok"], claimed)

    def test_admin_endpoints_require_token(self):
        for method, path in (("GET", "/api/agent-match/status"),
                             ("POST", "/api/agent-match/tick"),
                             ("POST", "/api/agent-match/start")):
            with self.subTest(path=path):
                code, _ = self._req(method, path)
                self.assertEqual(code, 401)

    def test_status_tracks_four_teams_and_blocks_before_freeze(self):
        code, created = self._admin("POST", "/api/agent-match/start",
                                    {"seed": 7, "playbookMode": "review"})
        self.assertEqual(code, 200, created)
        self.assertEqual(created["playbookPhase"], "preparing")

        code, status = self._admin("GET", "/api/agent-match/status")
        self.assertEqual(code, 200)
        self.assertTrue(status["ok"])
        self.assertEqual(status["run"], created["run"])
        self.assertEqual(status["teamCount"], 4)
        self.assertEqual(status["agentsPerTeam"], 1)
        self.assertEqual((status["claimed"], status["verified"], status["ready"]), (0, 0, 0))
        self.assertFalse(status["frozen"])
        self.assertFalse(status["canRunTick"])
        self.assertIn("4 支队伍尚无 Agent 认领", status["blockers"])
        self.assertIn("作战书尚未冻结，冻结后才允许推进时辰", status["blockers"])
        self.assertEqual(len(status["teamStates"]), 4)
        self.assertTrue(all(team["agents"] == [] for team in status["teamStates"]))

        self._claim_all()

        code, status = self._admin("GET", "/api/agent-match/status")
        self.assertEqual((status["claimed"], status["verified"], status["ready"]), (4, 4, 4))
        self.assertTrue(all(team["alive"] for team in status["teamStates"]))
        self.assertTrue(all(team["slots"] == {"all": team["agents"][0]["agentId"]}
                            for team in status["teamStates"]))
        self.assertEqual(status["blockers"], ["作战书尚未冻结，冻结后才允许推进时辰"])
        self.assertFalse(status["canRunTick"])

        code, body = self._admin("POST", "/api/agent-match/tick", {})
        self.assertEqual(code, 409)
        self.assertEqual(body["code"], "409_PLAYBOOK_NOT_FROZEN")
        code, status = self._admin("GET", "/api/agent-match/status")
        self.assertEqual(status["tick"], 1)

    def test_first_tick_requires_all_four_teams_ready(self):
        code, created = self._admin("POST", "/api/agent-match/start",
                                    {"seed": 11, "playbookMode": "disabled"})
        self.assertEqual(code, 200, created)
        code, status = self._admin("GET", "/api/agent-match/status")
        self.assertTrue(status["frozen"])
        self.assertFalse(status["canRunTick"])

        code, body = self._admin("POST", "/api/agent-match/tick", {})
        self.assertEqual(code, 409)
        self.assertEqual(body["code"], "409_NOT_READY")
        self.assertIn("尚无 Agent 认领", body["hint"])

        cred = self._register("单人")
        self._signed("/agent/claim", cred, {"role": "all"})
        code, body = self._admin("POST", "/api/agent-match/tick", {})
        self.assertEqual((code, body["code"]), (409, "409_NOT_READY"))

        for i in range(3):
            extra = self._register(f"补齐{i}")
            self._signed("/agent/claim", extra, {"role": "all"})
        code, body = self._admin("POST", "/api/agent-match/tick", {})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["state"]["tick"], 2)

    def test_freeze_unlocks_first_tick(self):
        code, created = self._admin("POST", "/api/agent-match/start",
                                    {"seed": 9, "playbookMode": "review"})
        self.assertEqual(code, 200, created)
        match_id = created["run"]
        match = webapp.AGENT_MATCH["match"]
        self._claim_all()

        expected = {}
        for tid in sorted(match.st.teams):
            item = self.playbooks.submit(match_id, tid, f"{tid} 作战书", "agent", tid)
            self.playbooks.review(match_id, item["playbookId"], "APPROVED", "ok", "admin")
            expected[tid] = item["playbookId"]
        code, frozen = self._admin("POST", "/api/admin/playbook/freeze", {
            "matchId": match_id, "expected": expected,
            "idempotencyKey": "freeze-console",
        })
        self.assertEqual(code, 200, frozen)

        code, status = self._admin("GET", "/api/agent-match/status")
        self.assertTrue(status["frozen"])
        self.assertEqual(status["playbookPhase"], "running")
        self.assertTrue(status["canRunTick"])
        self.assertEqual(status["blockers"], [])

        code, ticked = self._admin("POST", "/api/agent-match/tick", {})
        self.assertEqual(code, 200, ticked)
        self.assertEqual(ticked["state"]["tick"], 2)
        self.assertFalse(ticked["state"]["ended"])


if __name__ == "__main__":
    unittest.main()
