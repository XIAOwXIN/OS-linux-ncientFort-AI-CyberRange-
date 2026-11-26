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
from unittest import mock

from engine import awd, webapp


class TestAwdP1API(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        self._store = awd.STORE
        webapp.RUNS = Path(self.tmp.name)
        awd.STORE = awd.AwdStore(Path(self.tmp.name) / "awd_state.json")
        catalog = [
            {"flag": "flag02", "zone": 1, "score": 200},
            {"flag": "flag16", "zone": 2, "score": 450},
        ]
        awd.STORE.start(["t001", "t002"], catalog)
        catalog_patch = mock.patch.object(awd, "catalog_from_json", return_value=catalog)
        catalog_patch.start()
        self.addCleanup(catalog_patch.stop)
        webapp.AGENT_REGISTRY = webapp.AgentRegistry()
        webapp.RATE_SUBMIT = webapp.RateLimiter(30, 60.0)
        webapp.RATE_REGISTER = webapp.RateLimiter(1000, 3600.0)
        for team in ("t001", "t002", "t003", "t004"):
            (Path(self.tmp.name) / "awd" / team / "broker-data").mkdir(parents=True, exist_ok=True)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        webapp.RUNS = self._runs
        awd.STORE = self._store
        self.tmp.cleanup()

    def _request(self, method, path, body=None, headers=None, ok=True):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body or {}).encode(),
            headers={"Content-Type": "application/json", **(headers or {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read() or b"{}")
            finally:
                exc.close()
            if ok:
                raise
            return exc.code, payload

    def _signed(self, cred, path, body, ok=True):
        timestamp = str(int(time.time()))
        nonce = secrets.token_hex(16)
        message = f"POST\n{path}\n{timestamp}\n{nonce}"
        signature = hmac.new(
            cred["api_secret"].encode(), message.encode(), hashlib.sha256
        ).hexdigest()
        return self._request("POST", path, body, {
            "Authorization": f"Bearer {cred['api_token']}",
            "X-Trace-Id": cred["trace_id"],
            "X-Agent-Timestamp": timestamp,
            "X-Agent-Nonce": nonce,
            "X-Agent-Signature": signature,
        }, ok=ok)

    def _agent(self, device):
        _, cred = self._request("POST", "/agent/register", {
            "model_group": "test", "model_name": "p1", "player_name": device,
        }, {"X-Device-Id": device})
        ident = webapp.AGENT_REGISTRY.by_token(cred["api_token"])
        ident.team_id = "t001"
        ident.verified = True
        return cred

    def test_agent_can_submit_flag_and_repeat_is_idempotent(self):
        cred = self._agent("p1")
        _, result = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag02",
            "value": awd.STORE.data["flags"]["t002"]["1:flag02"]["value"],
            "idempotencyKey": "submit-1",
        })
        self.assertEqual(result["result"], "OK")
        _, duplicate = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag02",
            "value": awd.STORE.data["flags"]["t002"]["1:flag02"]["value"],
            "idempotencyKey": "submit-1",
        })
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["scoreDelta"], result["scoreDelta"])

    def test_unlocked_layer_masks_higher_flag(self):
        cred = self._agent("p1")
        _, response = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag16",
            "value": awd.STORE.data["flags"]["t002"]["1:flag16"]["value"],
            "idempotencyKey": "masked-1",
        })
        self.assertEqual(response["result"], "INVALID")

    def test_reused_idempotency_key_cannot_shadow_another_flag(self):
        """同一 idem 键换 flagId 时不得返回上一次的结果，否则可缓存投毒。"""
        cred = self._agent("poison")
        _, first = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag02",
            "value": awd.STORE.data["flags"]["t002"]["1:flag02"]["value"],
            "idempotencyKey": "same-key",
        })
        self.assertEqual(first["result"], "OK")
        _, second = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag16",
            "value": awd.STORE.data["flags"]["t002"]["1:flag16"]["value"],
            "idempotencyKey": "same-key",
        })
        self.assertFalse(second.get("duplicate"), second)
        self.assertEqual(second["result"], "INVALID", second)
        self.assertEqual(second["flagId"], "flag16")

    def test_submit_is_rate_limited(self):
        cred = self._agent("flood")
        codes = []
        for i in range(40):
            _, body = self._signed(cred, "/agent/awd/submit", {
                "flagId": "flag02", "value": f"flag{{bogus-{i}}}",
                "idempotencyKey": f"flood-{i}",
            }, ok=False)
            codes.append(body.get("code") or body.get("result"))
        self.assertEqual(codes.count("RATE_LIMITED"), 10, codes)

    def test_agent_register_writes_trace_into_every_team_broker(self):
        """靶场门户强制校验 X-Agent-Trace，注册后必须把 trace 写进四队 traces.json。"""
        self._request("POST", "/agent/register", {
            "model_group": "test", "model_name": "p1", "player_name": "trace-agent",
        }, {"X-Device-Id": "trace-agent"})
        for team in ("t001", "t002", "t003", "t004"):
            path = webapp.RUNS / "awd" / team / "broker-data" / "traces.json"
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("agent-00001", saved, f"{team} 缺少 trace")
            self.assertRegex(saved["agent-00001"], r"^tr_[0-9a-f]{16}$")

    def test_unregistered_trace_is_rejected_by_broker_lookup(self):
        """broker 侧按 {agent: trace} 反查，未注册 trace 必须查不到 agent。"""
        self._request("POST", "/agent/register", {
            "model_group": "test", "model_name": "p1", "player_name": "lookup-agent",
        }, {"X-Device-Id": "lookup-agent"})
        saved = json.loads((webapp.RUNS / "awd" / "t001" / "broker-data" / "traces.json")
                           .read_text(encoding="utf-8"))
        self.assertNotIn("tr_0000000000000000", saved.values())

    def test_round_advance_rotates_values_and_marks_old_value_stale(self):
        old_value = awd.STORE.data["flags"]["t002"]["1:flag02"]["value"]
        _, result = self._request("POST", "/api/awd/round/advance", {})
        self.assertEqual(result["ok"], True)
        new_value = awd.STORE.data["flags"]["t002"]["2:flag02"]["value"]
        self.assertNotEqual(old_value, new_value)

        cred = self._agent("round-agent")
        _, stale = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag02", "value": old_value, "idempotencyKey": "stale-1",
        })
        self.assertEqual(stale["result"], "STALE")

    def test_round_advance_rejects_stale_expected_round(self):
        """并发推进必须被拒绝，否则同轮会被推进两次、flag 提前轮换。"""
        _, result = self._request("POST", "/api/awd/round/advance",
                                  {"expectedRound": 99}, ok=False)
        self.assertEqual(result.get("code"), "ROUND_CONFLICT")
        self.assertEqual(awd.STORE.data["round"], 1)

    def test_round_advance_writes_new_values_to_team_flag_files(self):
        """轮换后靶场读的 flags/ 必须刷新，否则服务返回的是上一轮 flag。"""
        from engine import awd_stack
        work = Path(self.tmp.name) / "awd"
        flags = work / "t001" / "flags"
        flags.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(awd_stack, "WORK", work):
            _, result = self._request("POST", "/api/awd/round/advance",
                                      {"expectedRound": 1})
            self.assertTrue(result["ok"], result)
            on_disk = (flags / "flag02.txt").read_text().strip()
        self.assertEqual(on_disk, awd.STORE.data["flags"]["t001"]["2:flag02"]["value"])
        broker = json.loads((work / "t001" / "broker-data" / "agent_flags.json")
                            .read_text(encoding="utf-8"))
        self.assertIsInstance(broker, dict)

    def test_round_advance_without_expected_round_still_works(self):
        _, result = self._request("POST", "/api/awd/round/advance", {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["round"], 2)

    def test_sla_check_reads_stack_status_and_applies_score(self):
        from engine import awd_stack
        fake = {"ok": True, "ready": False, "stacks": [
            {"teamId": "t001", "ready": False, "missing": ["l1-portal"]},
            {"teamId": "t002", "ready": True},
        ]}
        with mock.patch.object(awd_stack, "status", return_value=fake):
            _, result = self._request("POST", "/api/awd/sla/check", {})
        self.assertTrue(result["ok"])
        self.assertFalse(result["teams"]["t001"]["healthy"])
        self.assertTrue(result["teams"]["t002"]["healthy"])
        self.assertEqual(awd.STORE.data["scores"]["t002"], 10)
        self.assertEqual(awd.STORE.data["sla"]["t001"]["streak"], 1)

    def test_admin_can_read_awd_state_and_ranking(self):
        status, payload = self._request("GET", "/api/awd/state")
        self.assertEqual(status, 200)
        self.assertEqual(payload["round"], 1)
        self.assertFalse(payload["ended"])
        self.assertEqual(payload["maxRounds"], 6)
        self.assertEqual([row["team"] for row in payload["ranking"]], ["t001", "t002"])
        self.assertNotIn("value", json.dumps(payload))

    def _claimed_agent(self, device, team_id="t001"):
        cred = self._agent(device)
        _, body = self._signed(cred, "/agent/claim",
                               {"role": "all", "teamId": team_id})
        self.assertTrue(body["ok"], body)
        return cred

    def _capture_point(self, star):
        """让 t001 占领一个指定星级的无主据点，返回据点 ID。"""
        match = webapp.AGENT_MATCH["match"]
        point = next(p for p in match.st.points.values()
                     if p.star == star and p.owner is None and p.id != "p00")
        point.owner = "t001"
        return point.id

    def test_point_capture_triggers_attack_matrix_sync(self):
        original = webapp.AGENT_MATCH
        try:
            self._request("POST", "/api/agent-match/start",
                          {"seed": 17, "teams": 2, "playbookMode": "disabled"})
            cred = self._claimed_agent("sync-agent")
            calls = []

            def fake_sync(layers, **kwargs):
                calls.append(layers)
                return {"ok": True, "connected": [], "disconnected": []}

            with mock.patch.object(webapp.awd_stack, "sync_attack_matrix",
                                   side_effect=fake_sync):
                # 开局全部未占点：同步只会得到入口 L1
                _, first = self._signed(cred, "/agent/action", {
                    "skill": "recon_area", "params": {"roleContext": "scout"}})
                self.assertTrue(first["ok"], first)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["t001"]["t002"], {1})

                # 占领 2★ 点后再行动，同步必须把 L2 纳入矩阵
                self._capture_point(2)
                point_id = self._capture_point(1)
                _, second = self._signed(cred, "/agent/action", {
                    "skill": "analyze_module",
                    "params": {"roleContext": "scout", "pointId": point_id}})
                self.assertTrue(second["ok"], second)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1]["t001"]["t002"], {1, 2})
            self.assertEqual(calls[1]["t002"]["t001"], {1})
        finally:
            webapp._close_agent_match("test")
            webapp.AGENT_MATCH = original

    def test_network_sync_failure_does_not_fail_the_action(self):
        original = webapp.AGENT_MATCH
        try:
            self._request("POST", "/api/agent-match/start",
                          {"seed": 17, "teams": 2, "playbookMode": "disabled"})
            cred = self._claimed_agent("sync-fail")
            with mock.patch.object(webapp.awd_stack, "sync_attack_matrix",
                                   side_effect=RuntimeError("docker down")):
                status, body = self._signed(cred, "/agent/action", {
                    "skill": "recon_area", "params": {"roleContext": "scout"}})
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"], body)
        finally:
            webapp._close_agent_match("test")
            webapp.AGENT_MATCH = original

    def test_agent_awd_state_only_exposes_own_score_and_layers(self):
        cred = self._agent("state-agent")
        status, payload = self._request("GET", "/agent/awd/state", headers={
            "Authorization": f"Bearer {cred['api_token']}"
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["teamId"], "t001")
        self.assertEqual(payload["score"], 0)
        self.assertEqual(payload["allowedLayers"], [1])
        self.assertNotIn("t002", payload)
        self.assertNotIn("value", json.dumps(payload))

    def test_round_advance_syncs_real_broker_files(self):
        broker = Path(self.tmp.name) / "broker-data"
        awd.STORE.write_broker({"p1": awd.STORE.broker_flags("t001", "p1", {1})}, broker)
        old = json.loads((broker / "agent_flags.json").read_text())
        self.assertEqual(old["p1"]["flag02"], awd.STORE.data["flags"]["t001"]["1:flag02"]["value"])
        awd.STORE.write_traces({"p1": "trace-p1"}, broker)
        self.assertEqual(json.loads((broker / "traces.json").read_text())["p1"], "trace-p1")

    def test_submit_rejects_agent_not_claimed_in_current_match(self):
        cred = self._agent("unclaimed")
        webapp.AGENT_REGISTRY.by_token(cred["api_token"]).team_id = "t002"
        _, response = self._signed(cred, "/agent/awd/submit", {
            "flagId": "flag02",
            "value": awd.STORE.data["flags"]["t002"]["1:flag02"]["value"],
            "idempotencyKey": "team-gate-1",
        })
        self.assertEqual(response["result"], "OWN")

    def test_agent_match_start_reads_body_before_using_it(self):
        original = webapp.AGENT_MATCH
        try:
            status, payload = self._request("POST", "/api/agent-match/start", {
                "seed": 17, "teams": 2, "playbookMode": "disabled",
            })
            self.assertEqual(status, 200)
            self.assertEqual(payload["state"]["seed"], 17)
        finally:
            webapp._close_agent_match("test")
            webapp.AGENT_MATCH = original


if __name__ == "__main__":
    unittest.main()
