"""四队四 Agent 权限隔离验收：槽位、门禁、绑定归属与对局生命周期。"""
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

from engine import agent as agent_mod, config, webapp
from engine.agent import attestation_answer
from engine.challenge import ChallengeService
from engine.playbook import PlaybookStore
from engine.tool_gateway import ExecutionPolicy, InMemoryRunner, ToolCatalog, ToolGateway

CATALOG = {
    "challengeVersion": "cv-isolation-01",
    "challenges": [{
        "challengeId": "c-1s-web", "star": 1, "stages": ["S01"],
        "allowedTools": ["base.curl"],
        "maxCalls": 2, "maxOutputBytes": 256, "maxWallTimeMs": 1000,
    }],
}
TOOLS = {"schemaVersion": 1, "tools": [{
    "id": "base.curl", "name": "curl", "direction": "base",
    "command": "curl", "target": "windows"}]}


def _gateway() -> ToolGateway:
    return ToolGateway(ToolCatalog.from_dict(TOOLS), ExecutionPolicy({}), InMemoryRunner())


class _Base(unittest.TestCase):
    teams = 4

    def setUp(self):
        self.cfg = config.load()
        self.cfg["match"]["agents_per_team"] = 1
        self.tmp = tempfile.TemporaryDirectory()
        self.match = agent_mod.AgentMatch(self.cfg, 7, self.teams, Path(self.tmp.name))
        self.match.attach_catalog(CATALOG)
        self.match.configure_tool_gateway(_gateway())
        self.match.st.teams  # 触发状态构建
        self.registry = agent_mod.AgentRegistry()

    def tearDown(self):
        self.match.close()
        self.tmp.cleanup()

    def _ident(self, name: str, verified: bool = True):
        ident = self.registry.register(model_group="deepseek", model_name="qa",
                                       model_url="", device_id=name, player_name=name)
        ident.verified = verified
        return ident

    def _claimed(self, name: str, team_id: str | None = None, verified: bool = True):
        ident = self._ident(name, verified=verified)
        result = self.match.claim(ident, "all", team_id)
        self.assertTrue(result["ok"], result)
        return ident, result["teamId"]

    def _own_point(self, team_id: str, star: int = 2):
        team = self.match.st.teams[team_id]
        point = next(p for p in self.match.st.points.values()
                     if p.star == star and p.owner is None)
        point.owner = team_id
        team.ever_owned = True
        return point


class TestSlotIsolation(_Base):
    def test_single_agent_match_rejects_role_slots(self):
        """每队只有 all 槽位：用 scout/builder/striker 认领会直接越权占位。"""
        for role in ("scout", "builder", "striker"):
            ident = self._ident(f"mix-{role}")
            result = self.match.claim(ident, role)
            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "BAD_ROLE")
            self.assertIsNone(ident.team_id)
        self.assertEqual(self.match.slots, {})

    def test_one_agent_cannot_hold_two_teams(self):
        ident, team = self._claimed("双占")
        again = self.match.claim(ident, "all", "t004" if team != "t004" else "t003")
        self.assertFalse(again["ok"])
        self.assertEqual(again["code"], "409_ALREADY_CLAIMED")
        self.assertEqual(self.match.slots[team], {"all": ident.agent_id})

    def test_second_agent_cannot_take_claimed_team(self):
        _, team = self._claimed("先到")
        late = self._ident("后到")
        result = self.match.claim(late, "all", team)
        self.assertEqual(result["code"], "NO_SLOT")
        self.assertEqual(len(self.match.slots[team]), 1)

    def test_four_agents_fill_four_teams_exactly(self):
        teams = [self._claimed(f"agent-{i}")[1] for i in range(4)]
        self.assertEqual(sorted(teams), ["t001", "t002", "t003", "t004"])
        extra = self._ident("第五人")
        self.assertEqual(self.match.claim(extra, "all")["code"], "NO_SLOT")

    def test_reclaim_after_forfeit_moves_to_free_team_only(self):
        ident, team = self._claimed("弃赛")
        self.match._release(ident)
        self.assertEqual(self.match.slots, {})
        again = self.match.claim(ident, "all", team)
        self.assertTrue(again["ok"])
        self.assertEqual(again["teamId"], team)

    def test_claim_from_previous_match_is_rebound(self):
        ident, team = self._claimed("跨局")
        ident.match_id = "agent_20260101_000000"
        result = self.match.claim(ident, "all")
        self.assertTrue(result["ok"])
        self.assertEqual(result["teamId"], team)
        self.assertEqual(ident.match_id, self.match.match_id)

class TestSharedGate(_Base):
    def test_playbook_gate_blocks_action_and_reservation_equally(self):
        ident, team = self._claimed("门禁甲")
        pool = self.match.st.teams[team].pool
        self.match.set_playbook_state("review", "review")
        act = self.match.submit(ident, "recon_area", {"roleContext": "scout"})
        res = self.match.reserve_challenge(ident, "recon_area",
                                           {"roleContext": "scout"}, "k-gate-pb")
        self.assertEqual(act["code"], "409_PLAYBOOK_NOT_FROZEN")
        self.assertEqual(res["code"], act["code"])
        self.assertEqual(self.match.st.teams[team].pool, pool)

    def test_pause_blocks_action_and_reservation_equally(self):
        ident, _ = self._claimed("门禁乙")
        ident.paused_until = 2 ** 31
        act = self.match.submit(ident, "recon_area", {"roleContext": "scout"})
        res = self.match.reserve_challenge(ident, "recon_area",
                                           {"roleContext": "scout"}, "k-gate-pause")
        self.assertEqual(act["code"], "PAUSED")
        self.assertEqual(res["code"], act["code"])

    def test_unverified_blocks_action_and_reservation_equally(self):
        ident = self._ident("门禁丙", verified=False)
        self.assertTrue(self.match.claim(ident, "all")["ok"])
        act = self.match.submit(ident, "recon_area", {"roleContext": "scout"})
        res = self.match.reserve_challenge(ident, "recon_area",
                                           {"roleContext": "scout"}, "k-gate-verify")
        self.assertEqual(act["code"], "403_MODEL_VERIFY")
        self.assertEqual(res["code"], act["code"])

    def test_match_end_blocks_action_and_reservation_equally(self):
        ident, _ = self._claimed("门禁丁")
        self.match.ended = ("t001", "max_ticks")
        act = self.match.submit(ident, "recon_area", {"roleContext": "scout"})
        res = self.match.reserve_challenge(ident, "recon_area",
                                           {"roleContext": "scout"}, "k-gate-end")
        self.assertEqual(act["code"], "MATCH_ENDED")
        self.assertEqual(res["code"], act["code"])

    def test_released_slot_blocks_action_and_reservation_equally(self):
        ident, _ = self._claimed("门禁戊")
        self.match.slots.clear()
        act = self.match.submit(ident, "recon_area", {"roleContext": "scout"})
        res = self.match.reserve_challenge(ident, "recon_area",
                                           {"roleContext": "scout"}, "k-gate-slot")
        self.assertEqual(act["code"], "NO_SLOT")
        self.assertEqual(res["code"], act["code"])


class TestAllRoleReservationFlow(_Base):
    def setUp(self):
        super().setUp()
        self.ident, self.team = self._claimed("绑定甲")
        self.point = self._own_point(self.team)

    def _reserve(self, key: str = "k-bind", role: str = "scout"):
        return self.match.reserve_challenge(
            self.ident, "recon_area", {"roleContext": role}, key)

    def test_all_identity_binds_polls_and_cancels(self):
        reserved = self._reserve()
        self.assertTrue(reserved["ok"], reserved)
        attempt = reserved["challenge"]["attemptId"]
        bound = self.match.bind_challenge_for(self.ident, attempt, "c-1s-web",
                                              self.point.id)
        self.assertTrue(bound["ok"], bound)
        self.assertEqual(bound["challenge"]["generation"], 1)
        started = self.match.start_challenge(attempt)
        self.assertTrue(started["ok"], started)
        polled = self.match.poll_challenge_for(self.ident, attempt)
        self.assertEqual(polled["code"], "OK")
        cancelled = self.match.cancel_challenge(self.ident, attempt)
        self.assertEqual(cancelled["challenge"]["state"], "CANCELLED")

    def test_all_identity_can_use_bound_tool_policy(self):
        reserved = self._reserve("k-rpc")
        attempt = reserved["challenge"]["attemptId"]
        bound = self.match.bind_challenge_for(self.ident, attempt, "c-1s-web",
                                              self.point.id)
        challenge = bound["challenge"]
        request = {"attemptId": attempt, "agentId": self.ident.agent_id,
                   "teamId": self.team, "instanceId": challenge["instanceId"],
                   "generation": challenge["generation"],
                   "toolId": "base.curl", "targetId": self.point.id,
                   "arguments": {"url": "https://example.test"},
                   "idempotencyKey": "rpc-all-1"}
        submitted = self.match.tool_submit(self.ident, request)
        self.assertTrue(submitted.get("ok"), submitted)
        execution = submitted["executionId"]
        self.assertTrue(self.match.tool_poll(self.ident, execution)["ok"])
        self.assertTrue(self.match.tool_cancel(self.ident, execution)["ok"])

    def test_generation_rotation_revokes_bound_tool(self):
        reserved = self._reserve("k-rpc-rotate")
        attempt = reserved["challenge"]["attemptId"]
        bound = self.match.bind_challenge_for(self.ident, attempt, "c-1s-web",
                                              self.point.id)
        challenge = bound["challenge"]
        request = {"attemptId": attempt, "agentId": self.ident.agent_id,
                   "teamId": self.team, "instanceId": challenge["instanceId"],
                   "generation": challenge["generation"],
                   "toolId": "base.curl", "targetId": self.point.id,
                   "arguments": {"url": "https://example.test"},
                   "idempotencyKey": "rpc-rot-1"}
        self.assertTrue(self.match.tool_submit(self.ident, request).get("ok"))
        rotated = self.match.rotate_generation(challenge["instanceId"])
        self.assertEqual(rotated["instance"]["generation"], 2)
        stale = dict(request, idempotencyKey="rpc-rot-2")
        result = self.match.tool_submit(self.ident, stale)
        self.assertFalse(result.get("ok"), result)
        self.assertEqual(result["code"], "409_GENERATION")

    def test_role_context_is_kept_per_skill(self):
        team = self.match.st.teams[self.team]
        pool = team.pool
        reserved = self._reserve("k-role-violation", role="builder")
        self.assertFalse(reserved["ok"])
        self.assertEqual(reserved["code"], "403_ROLE")
        self.assertEqual(team.pool, pool)


class TestCrossTeamIsolation(_Base):
    def setUp(self):
        super().setUp()
        self.owner, self.owner_team = self._claimed("主队")
        self.other, self.other_team = self._claimed("客队")
        self.point = self._own_point(self.owner_team)

    def _attempt(self) -> str:
        reserved = self.match.reserve_challenge(
            self.owner, "recon_area", {"roleContext": "scout"}, "k-cross")
        return reserved["challenge"]["attemptId"]

    def test_cross_team_cannot_bind_or_poll_or_cancel(self):
        attempt = self._attempt()
        self.assertEqual(self.match.bind_challenge_for(
            self.other, attempt, "c-1s-web", self.point.id)["code"], "404_ATTEMPT")
        self.assertEqual(self.match.poll_challenge_for(
            self.other, attempt)["code"], "404_ATTEMPT")
        self.assertEqual(self.match.cancel_challenge(
            self.other, attempt)["code"], "404_ATTEMPT")

    def test_cross_team_cannot_use_bound_tool(self):
        attempt = self._attempt()
        bound = self.match.bind_challenge_for(self.owner, attempt, "c-1s-web",
                                              self.point.id)
        challenge = bound["challenge"]
        request = {"attemptId": attempt, "agentId": self.other.agent_id,
                   "teamId": self.other_team, "instanceId": challenge["instanceId"],
                   "generation": challenge["generation"], "toolId": "base.curl",
                   "targetId": self.point.id, "arguments": {},
                   "idempotencyKey": "rpc-cross"}
        self.assertEqual(self.match.tool_submit(self.other, request)["code"], "404_ATTEMPT")


class TestMatchLifecycle(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.cfg["match"]["agents_per_team"] = 1
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        self.match = agent_mod.AgentMatch(self.cfg, 7, 4, self.out)
        self.registry = agent_mod.AgentRegistry()

    def tearDown(self):
        self.match.close()
        self.tmp.cleanup()

    def _claimed(self):
        ident = self.registry.register(model_group="deepseek", model_name="qa",
                                       model_url="", device_id="life", player_name="life")
        ident.verified = True
        self.assertTrue(self.match.claim(ident, "all")["ok"])
        return ident

    def test_close_stops_challenge_worker_and_releases_slots(self):
        self._claimed()
        service = self.match.challenge_service
        self.assertTrue(service._worker.is_alive())
        self.match.close()
        self.assertFalse(service._worker.is_alive())
        self.assertEqual(self.match.slots, {})
        with self.assertRaises(Exception):
            service.store.db.execute("SELECT 1")

    def test_close_is_idempotent(self):
        self._claimed()
        self.match.close()
        self.match.close()
        self.assertEqual(self.match.slots, {})

    def test_reopening_match_does_not_reuse_old_attempts(self):
        ident = self._claimed()
        reserved = self.match.reserve_challenge(
            ident, "recon_area", {"roleContext": "scout"}, "k-old-match")
        attempt = reserved["challenge"]["attemptId"]
        self.match.close()
        second = agent_mod.AgentMatch(self.cfg, 7, 4, self.out / "second")
        try:
            self.assertIsNone(second.quota.get(attempt))
            self.assertTrue(second.claim(ident, "all")["ok"])
            self.assertEqual(second.poll_challenge_for(ident, attempt)["code"],
                             "404_ATTEMPT")
            self.assertNotEqual(second.match_id, self.match.match_id)
        finally:
            second.close()

    def test_finished_match_closes_background_resources(self):
        ident = self._claimed()
        service = self.match.challenge_service
        for _ in range(self.match.max_ticks + 2):
            out = self.match.tick()
            if out.get("ended"):
                break
        self.assertTrue(self.match.result)
        self.assertFalse(service._worker.is_alive())
        self.assertEqual(self.match.slots, {})

    def test_playbook_store_is_separate_from_match_lifecycle(self):
        """作战书库属于服务级资源，不随单局结束关闭。"""
        with tempfile.TemporaryDirectory() as tmp:
            store = PlaybookStore(Path(tmp) / "playbooks.sqlite3")
            try:
                self.match.close()
                self.assertEqual(store.db.execute("SELECT 1").fetchone()[0], 1)
            finally:
                store.close()


def _sign(secret: str, method: str, path: str, ts: str, nonce: str) -> str:
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


class TestMatchSwitchLifecycle(unittest.TestCase):
    """管理台重开局：旧对局的 worker、SQLite 与事件文件必须释放。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        webapp.RUNS = Path(self.tmp.name)
        webapp.CURRENT["run"] = None
        webapp.AGENT_MATCH["match"] = None
        webapp.AGENT_REGISTRY = webapp.AgentRegistry()
        self._limiters = (webapp.RATE_REGISTER, webapp.RATE_AGENT, webapp.RATE_START)
        webapp.RATE_REGISTER = webapp.RateLimiter(10, 3600.0)
        webapp.RATE_AGENT = webapp.RateLimiter(6000, 60.0)
        webapp.RATE_START = webapp.RateLimiter(60, 60.0)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        webapp._close_agent_match("test_teardown")
        self.httpd.shutdown()
        self.httpd.server_close()
        webapp.RUNS = self._runs
        webapp.AGENT_MATCH["match"] = None
        webapp.RATE_REGISTER, webapp.RATE_AGENT, webapp.RATE_START = self._limiters
        self.tmp.cleanup()

    def _req(self, method, path, body=None, headers=None, ok=True):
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
        _, cred = self._req("POST", "/agent/register", {
            "model_group": "deepseek", "model_name": "deepseek-chat",
            "model_url": "https://api.deepseek.com/v1", "player_name": player,
        }, {"X-Device-Id": "switch-device"})
        _, challenge = self._signed("/agent/model/challenge", cred, {})
        self._signed("/agent/model/verify", cred, {
            "nonce": challenge["nonce"],
            "answer": attestation_answer(challenge["nonce"]),
        })
        return cred

    def test_restart_closes_previous_match_and_rebinds_claims(self):
        cred = self._register("重开甲")
        status, first = self._req("POST", "/api/agent-match/start",
                                  {"seed": 7, "teams": 4})
        self.assertEqual(status, 200)
        old = webapp.AGENT_MATCH["match"]
        old_service = old.challenge_service
        _, claim = self._signed("/agent/claim", cred, {"role": "all"})
        self.assertTrue(claim["ok"])
        old_team = claim["teamId"]
        reserved = self._signed("/agent/challenge/reserve", cred, {
            "skill": "recon_area", "params": {"roleContext": "scout"},
            "idempotencyKey": "k-restart",
        })[1]
        self.assertTrue(reserved["ok"], reserved)
        old_attempt = reserved["challenge"]["attemptId"]

        # 同名秒级开局，避免 runs 目录时间戳冲突
        time.sleep(1.05)
        status, second = self._req("POST", "/api/agent-match/start",
                                   {"seed": 8, "teams": 4})
        self.assertEqual(status, 200)
        new = webapp.AGENT_MATCH["match"]
        self.assertIsNot(new, old)
        self.assertFalse(old_service._worker.is_alive())
        self.assertEqual(old.slots, {})
        self.assertTrue(old._closed)

        # 新局里同一 Agent 必须重新认领，旧 attempt 不再有效
        stale = self._signed("/agent/challenge/cancel", cred, {"attemptId": old_attempt})[1]
        self.assertEqual(stale["code"], "NO_SLOT")
        _, again = self._signed("/agent/claim", cred, {"role": "all"})
        self.assertTrue(again["ok"])
        self.assertIn(again["teamId"], new.st.teams)
        self.assertNotEqual(again["state"]["seed"], old.seed)
        # 换局后仍能正常预留，说明账本与新局同步
        reserved2 = self._signed("/agent/challenge/reserve", cred, {
            "skill": "recon_area", "params": {"roleContext": "scout"},
            "idempotencyKey": "k-restart-2",
        })[1]
        self.assertTrue(reserved2["ok"], reserved2)

    def test_invalid_playbook_mode_does_not_leave_half_open_match(self):
        old = webapp.AGENT_MATCH["match"]
        status, body = self._req("POST", "/api/agent-match/start",
                                 {"seed": 7, "teams": 4, "playbookMode": "bogus"},
                                 ok=False)
        self.assertEqual(status, 400)
        self.assertEqual(webapp.AGENT_MATCH["match"], old)
        # 失败开局不留下可被锁定的 SQLite 句柄
        leftovers = [d for d in Path(self.tmp.name).iterdir() if d.is_dir()]
        for run_dir in leftovers:
            db = run_dir / "a3_challenges.sqlite3"
            if db.exists():
                db.unlink()


if __name__ == "__main__":
    unittest.main()
