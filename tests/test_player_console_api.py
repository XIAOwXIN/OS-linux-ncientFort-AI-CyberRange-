"""选手页后端契约：状态扩展字段、技能表与异步挑战启动归属。"""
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


class TestPlayerConsoleAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        self._registry = webapp.AGENT_REGISTRY
        self._playbooks = webapp.PLAYBOOKS
        self._limiters = (webapp.RATE_REGISTER, webapp.RATE_AGENT, webapp.RATE_START)
        webapp.RUNS = Path(self.tmp.name)
        webapp.CURRENT["run"] = None
        webapp.AGENT_MATCH["match"] = None
        webapp.AGENT_REGISTRY = webapp.AgentRegistry(Path(self.tmp.name) / "agents.json")
        webapp.PLAYBOOKS = self.store = PlaybookStore(Path(self.tmp.name) / "playbooks.sqlite3")
        webapp.RATE_REGISTER = webapp.RateLimiter(50, 3600.0)
        webapp.RATE_AGENT = webapp.RateLimiter(6000, 60.0)
        webapp.RATE_START = webapp.RateLimiter(60, 60.0)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self._seq = 0

    def tearDown(self):
        webapp._close_agent_match("test_teardown")
        self.httpd.shutdown()
        self.httpd.server_close()
        webapp.RUNS = self._runs
        webapp.AGENT_REGISTRY = self._registry
        webapp.PLAYBOOKS = self._playbooks
        webapp.AGENT_MATCH["match"] = None
        webapp.RATE_REGISTER, webapp.RATE_AGENT, webapp.RATE_START = self._limiters
        self.store.close()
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

    def _bearer_get(self, path, cred):
        return self._req("GET", path, None, {"Authorization": f"Bearer {cred['api_token']}"})

    def _register(self, player: str) -> dict:
        self._seq += 1
        _, cred = self._req("POST", "/agent/register", {
            "model_group": "deepseek", "model_name": "deepseek-chat",
            "model_url": "https://api.deepseek.com/v1", "player_name": player,
        }, {"X-Device-Id": f"player-dev-{self._seq}"})
        _, challenge = self._signed("/agent/model/challenge", cred, {})
        _, verified = self._signed("/agent/model/verify", cred, {
            "nonce": challenge["nonce"],
            "answer": attestation_answer(challenge["nonce"]),
        })
        self.assertTrue(verified["verified"])
        return cred

    def test_public_skills_match_engine_tables(self):
        code, data = self._req("GET", "/api/public/skills")
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        skills = {s["skill"]: s for s in data["skills"]}
        self.assertEqual(skills["recon_area"]["roles"], ["scout"])
        self.assertEqual(skills["recon_area"]["cost"], 1)
        self.assertEqual(skills["team_msg"]["cost"], 0)
        self.assertEqual(sorted(skills["build_outpost"]["roles"]), ["builder", "scout"])
        self.assertTrue(skills["team_msg"]["implemented"])

    def test_state_exposes_player_fields(self):
        cred = self._register("选手甲")
        _, created = self._req("POST", "/api/agent-match/start",
                               {"seed": 7, "playbookMode": "review"})
        self.assertEqual(created["run"], webapp.AGENT_MATCH["match"].playbook_match_id)
        _, claim = self._signed("/agent/claim", cred, {"role": "all"})
        self.assertTrue(claim["ok"])

        code, state = self._bearer_get("/agent/state?after=0", cred)
        self.assertEqual(code, 200)
        self.assertEqual(state["matchId"], created["run"])
        self.assertEqual(state["myTeamId"], claim["teamId"])
        self.assertEqual(state["playbook"], {"mode": "review", "phase": "preparing"})
        self.assertEqual(state["reservations"], [])
        self.assertEqual(state["catalogChallenges"], [])
        self.assertIn(claim["teamId"], state["teams"])
        # 已认领者可读共享事件流（至少包含开局 MATCH_STARTED）
        self.assertTrue(any(e["type"] == "MATCH_STARTED" for e in state["events"]))

        # 未认领的 Agent 只能拿到空预留视图，不泄露他队记录
        other = self._register("选手乙")
        _, other_state = self._bearer_get("/agent/state?after=0", other)
        self.assertIsNone(other_state["myTeamId"])
        self.assertEqual(other_state["reservations"], [])
        # 未认领者同样不读取对局事件流
        self.assertEqual(other_state["events"], [])

    def test_challenge_start_requires_ownership(self):
        owner = self._register("队主")
        self._req("POST", "/api/agent-match/start", {"seed": 7, "playbookMode": "disabled"})
        _, claim = self._signed("/agent/claim", owner, {"role": "all"})
        self.assertTrue(claim["ok"])
        reserved = self._signed("/agent/challenge/reserve", owner, {
            "skill": "recon_area", "params": {"roleContext": "scout"},
            "idempotencyKey": "k-player-start",
        })[1]
        self.assertTrue(reserved["ok"], reserved)
        attempt = reserved["challenge"]["attemptId"]

        # 跨队 Agent 不能启动他人预留
        other = self._register("外人")
        _, other_claim = self._signed("/agent/claim", other, {"role": "all"})
        self.assertTrue(other_claim["ok"])
        code, denied = self._signed("/agent/challenge/start", other, {"attemptId": attempt})
        self.assertEqual(code, 200)
        self.assertEqual(denied["code"], "404_ATTEMPT")

        # 归属校验通过后正常启动
        code, started = self._signed("/agent/challenge/start", owner, {"attemptId": attempt})
        self.assertEqual(code, 200, started)
        self.assertTrue(started["ok"], started)
        self.assertEqual(started["challenge"]["state"], "RUNNING")
        code, polled = self._signed("/agent/challenge/poll", owner, {"attemptId": attempt})
        self.assertEqual(polled["code"], "OK")

        # 状态视图应包含该预留记录
        _, state = self._bearer_get("/agent/state?after=0", owner)
        rows = [r for r in state["reservations"] if r["attemptId"] == attempt]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "RUNNING")
        self.assertIn("tick", rows[0])

    def test_challenge_start_rejects_unknown_attempt(self):
        cred = self._register("空 attempt")
        self._req("POST", "/api/agent-match/start", {"seed": 7})
        self._signed("/agent/claim", cred, {"role": "all"})
        code, body = self._signed("/agent/challenge/start", cred, {"attemptId": "a_999999"})
        self.assertEqual(code, 200)
        self.assertEqual(body["code"], "404_ATTEMPT")


if __name__ == "__main__":
    unittest.main()
