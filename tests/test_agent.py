"""Agent 接入：注册、模型自证与步进对局。"""
import tempfile
import unittest
from pathlib import Path

from engine import agent as agent_mod
from engine import config
from engine.actions import perform


class TestRegistry(unittest.TestCase):
    def test_register_returns_credentials(self):
        reg = agent_mod.AgentRegistry()
        ident = reg.register(model_group="deepseek", model_name="deepseek-chat",
                             model_url="https://api.deepseek.com/v1",
                             device_id="dev-1", player_name="测试甲")
        self.assertTrue(ident.api_token)
        self.assertTrue(ident.api_secret)
        self.assertTrue(ident.trace_id.startswith("tr_"))
        self.assertEqual(ident.model_group, "deepseek")
        self.assertIs(reg.by_token(ident.api_token), ident)

    def test_secret_not_in_public(self):
        reg = agent_mod.AgentRegistry()
        ident = reg.register(model_group="gpt", model_name="m", model_url="",
                             device_id="d", player_name="p")
        self.assertNotIn("api_secret", ident.public())

    def test_unknown_model_group_falls_back(self):
        reg = agent_mod.AgentRegistry()
        ident = reg.register(model_group="不存在的厂商", model_name="m", model_url="",
                             device_id="d", player_name="p")
        self.assertEqual(ident.model_group, "other")

    def test_persistence_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agents.json"
            reg = agent_mod.AgentRegistry(path)
            ident = reg.register(model_group="qwen", model_name="m", model_url="",
                                 device_id="d", player_name="p")
            again = agent_mod.AgentRegistry(path)
            self.assertIs(again.by_token(ident.api_token), again.by_id(ident.agent_id))


class TestAttestation(unittest.TestCase):
    def test_challenge_verify(self):
        att = agent_mod.Attestation()
        reg = agent_mod.AgentRegistry()
        ident = reg.register(model_group="deepseek", model_name="m", model_url="",
                             device_id="d", player_name="p")
        ch = att.challenge()
        answer = agent_mod.attestation_answer(ch["nonce"])
        res = att.verify(ident, ch["nonce"], answer)
        self.assertTrue(res["verified"])
        self.assertTrue(ident.verified)

    def test_wrong_answer_rejected(self):
        att = agent_mod.Attestation()
        reg = agent_mod.AgentRegistry()
        ident = reg.register(model_group="deepseek", model_name="m", model_url="",
                             device_id="d", player_name="p")
        ch = att.challenge()
        res = att.verify(ident, ch["nonce"], "WRONG")
        self.assertFalse(res["verified"])
        self.assertFalse(ident.verified)

    def test_nonce_single_use(self):
        att = agent_mod.Attestation()
        reg = agent_mod.AgentRegistry()
        ident = reg.register(model_group="deepseek", model_name="m", model_url="",
                             device_id="d", player_name="p")
        ch = att.challenge()
        ans = agent_mod.attestation_answer(ch["nonce"])
        self.assertTrue(att.verify(ident, ch["nonce"], ans)["verified"])
        self.assertFalse(att.verify(ident, ch["nonce"], ans)["verified"])


class TestAgentMatch(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        # 多 Agent 模式（斥候/司工/锐士各一名）的单测：显式覆盖默认的四队四 Agent 配置
        self.cfg["match"]["agents_per_team"] = 3

    def _ident(self, reg, name="甲"):
        return reg.register(model_group="deepseek", model_name="m", model_url="",
                            device_id=name, player_name=name)

    def _verified_match(self, seed=7, teams=2):
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, seed, teams)
        ids = []
        for i in range(teams):
            ident = self._ident(reg, f"d{i}")
            ident.verified = True
            self.assertTrue(m.claim(ident, "scout")["ok"])
            ids.append(ident)
        return m, ids

    def _verified(self, reg, m, role, team_id=None, verified=True):
        ident = self._ident(reg, f"{role}-{team_id or 'auto'}")
        ident.verified = verified
        res = m.claim(ident, role, team_id)
        self.assertTrue(res["ok"], res)
        return ident

    def test_claim_binds_role_slot(self):
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        sc = self._verified(reg, m, "scout", "t001")
        bd = self._verified(reg, m, "builder", "t001")
        st = self._verified(reg, m, "striker", "t001")
        self.assertEqual((sc.team_id, sc.role), ("t001", "scout"))
        self.assertEqual(bd.team_id, "t001")
        self.assertEqual(st.role, "striker")
        self.assertEqual(len(m.slots["t001"]), 3)

    def test_claim_bad_role(self):
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        ident = self._ident(reg, "a")
        res = m.claim(ident, "warrior")
        self.assertEqual(res["code"], "BAD_ROLE")

    def test_claim_same_role_same_team_conflict(self):
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        self._verified(reg, m, "scout", "t001")
        ident = self._ident(reg, "b")
        ident.verified = True
        res = m.claim(ident, "scout", "t001")   # 该队 scout 已被认领
        self.assertEqual(res["code"], "NO_SLOT")

    def test_submit_requires_verified(self):
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        ident = self._verified(reg, m, "scout", "t001", verified=False)
        res = m.submit(ident, "recon_area", {})
        self.assertEqual(res["code"], "403_MODEL_VERIFY")

    def test_submit_requires_claim(self):
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        ident = self._ident(reg, "a")
        ident.verified = True
        res = m.submit(ident, "recon_area", {})
        self.assertEqual(res["code"], "NO_SLOT")

    def test_cross_role_skill_rejected(self):
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        sc = self._verified(reg, m, "scout", "t001")
        res = m.submit(sc, "raid_point", {"pointId": "p12"})   # 袭扰属锐士
        self.assertEqual(res["code"], "403_ROLE")

    def test_precise_error_codes(self):
        """卡死级修复：建点/清剿前置返回精确码 + 处置提示，阶段门禁带解锁路径。"""
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        st = m.st
        t1 = st.teams["t001"]
        scout, builder = t1.agents["scout"], t1.agents["builder"]
        scout.quota = builder.quota = 20
        p1 = next(p for p in st.points.values() if p.owner is None and p.star == 1)
        p2 = next(p for p in st.points.values() if p.owner is None and p.star == 2)
        # 情报不足建点
        res = perform(st, t1, scout, "build_outpost", {"pointId": p1.id})
        self.assertEqual(res["code"], "410_NEED_COVERAGE")
        self.assertIn("hint", res)
        # 星级超斥候上限
        res = perform(st, t1, scout, "build_outpost", {"pointId": p2.id})
        self.assertEqual(res["code"], "423_STAR_TOO_HIGH")
        # 司工未解锁：阶段门禁带解锁路径
        res = perform(st, t1, builder, "build_outpost", {"pointId": p1.id})
        self.assertEqual(res["code"], "423_LOCKED")
        self.assertIn("解锁", res.get("hint", ""))
        # 情报够但守军未清
        p2.cover[t1.id] = float(self.cfg["analysis"]["coverage_cap"])
        p2.cover_tick[t1.id] = -999
        self.assertEqual(perform(st, t1, t1.agents["striker"], "raid_point",
                                 {"pointId": p2.id})["code"], "423_LOCKED")  # 锐士也未解锁

    def test_scout_action_executes(self):
        m, ids = self._verified_match()
        res = m.submit(ids[0], "recon_area", {})   # 斥候开局可用
        self.assertTrue(res["ok"])

    def test_tick_advances(self):
        m, ids = self._verified_match()
        self.assertEqual(m.snapshot()["tick"], 1)
        snap = m.tick()
        self.assertIn("tick", snap)
        self.assertEqual(m.snapshot()["tick"], 2)

    def test_tick_to_end_produces_result(self):
        m, ids = self._verified_match(seed=11, teams=2)
        for _ in range(30):
            out = m.tick()
            if out.get("ended"):
                break
        self.assertTrue(m.result is not None or out.get("ended"))
        if m.result:
            self.assertIn(m.result["reason"], {"capital", "last_team", "max_ticks"})
            self.assertTrue(m.result["ranking"])

    # ---------------- 规则 3.5：出局释放槽位 ----------------
    def test_eliminated_team_slots_released(self):
        """队伍出局后角色槽位释放，且已被淘汰的队伍无法重新认领。"""
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        sc = self._verified(reg, m, "scout", "t001")
        self.assertEqual(len(m.slots["t001"]), 1)
        t1 = m.st.teams["t001"]
        t1.ever_owned = True                          # 假装曾建点，启动淘汰倒计时
        for _ in range(3):
            m.tick()
        self.assertFalse(t1.alive)
        self.assertEqual(m.slots.get("t001", {}), {})  # 槽位已释放
        res = m.claim(sc, "scout", "t001")            # 死队不再认领
        self.assertEqual(res["code"], "TEAM_ELIMINATED")
        res = m.submit(sc, "team_msg", {"text": "还能发吗"})
        self.assertEqual(res["code"], "TEAM_ELIMINATED")

    def test_slot_release_event_logged(self):
        reg = agent_mod.AgentRegistry()
        m = agent_mod.AgentMatch(self.cfg, 7, 2)
        self._verified(reg, m, "scout", "t001")
        self._verified(reg, m, "builder", "t001")
        t1 = m.st.teams["t001"]
        t1.ever_owned = True
        captured = []
        orig_log = m.st.log
        def spy(type_, payload, team_id=None, agent_id=None):
            captured.append(type_)
            return orig_log(type_, payload, team_id=team_id, agent_id=agent_id)
        m.st.log = spy
        for _ in range(3):
            m.tick()
        self.assertIn("TEAM_ELIMINATED", captured)
        self.assertIn("SLOTS_RELEASED", captured)


if __name__ == "__main__":
    unittest.main()
