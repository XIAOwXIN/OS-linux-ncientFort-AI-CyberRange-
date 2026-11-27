"""五环动作：校验 → 扣配额/资源 → 结算 → 写事件。"""
from __future__ import annotations

from . import rules
from .state import SPEC_KEY, MatchState, Point, Team

# 配额消耗：唯一基准见文档 §8.2
COST = {
    "recon_area": 1, "recon_scan": 1, "trace_follow": 1, "counter_recon": 1, "probe": 0.5,
    "analyze_module": 1,
    "raid_point": 1, "ambush": 1,
    "breach": 2, "solve": 1, "vault": 2, "siege_engine": 1,
    "fortify": 1, "fortify_wall": 1.5, "deploy_honeypot": 1, "build_outpost": 2,
    "upgrade_point": 2,
    "build_supply_route": 1.5, "abandon": 0.5,
    "garrison": 1, "repair": 1, "maintain_vault": 0.5, "watchtower": 1,
    "migrate_vault": 2,
    "reinforce": 1.5, "last_stand": 2,
    "implant_resident": 1.5, "exfiltrate": 1, "threat_hunt": 1,
    "influence_ops": 1, "counter_influence": 1,
    "team_msg": 0,
}

ROLE = {
    "recon_area": {"scout"}, "recon_scan": {"scout"}, "trace_follow": {"scout"},
    "counter_recon": {"scout"}, "probe": {"scout"}, "analyze_module": {"scout"},
    "raid_point": {"striker"}, "ambush": {"striker"},
    "breach": {"striker"}, "solve": {"striker"}, "vault": {"striker"},
    "siege_engine": {"striker"},
    "implant_resident": {"scout"}, "exfiltrate": {"scout"}, "threat_hunt": {"scout"},
    "influence_ops": {"striker"},
    "counter_influence": {"builder"},
    "fortify": {"builder"}, "fortify_wall": {"builder"}, "deploy_honeypot": {"builder"},
    "build_outpost": {"scout", "builder"}, "upgrade_point": {"scout", "builder"},
    "build_supply_route": {"builder"}, "abandon": {"builder"},
    "garrison": {"builder"}, "repair": {"builder"}, "maintain_vault": {"builder"},
    "migrate_vault": {"builder"},
    "watchtower": {"builder"},
    "reinforce": {"striker"}, "last_stand": {"striker"},
    "team_msg": {"scout", "builder", "striker"},
}

# 攻坚系技能：3★ 阶段前全部锁定，锐士只能袭扰
BREACH_SKILLS = {"breach", "solve", "vault", "siege_engine"}

RES_COST = {
    "breach": {"iron": 8},
    "siege_engine": {"iron": 5},
    "fortify": {"stone": 5},
    "fortify_wall": {"stone": 10},
    "deploy_honeypot": {"stone": 6, "iron": 3},
    "build_outpost": {"stone": 12, "food": 6},
    "build_supply_route": {"stone": 8},
    "garrison": {"food": 3},
    "repair": {"stone": 4, "food": 4},
    "reinforce": {"food": 8},
    "last_stand": {"food": 10, "stone": 8},
    "implant_resident": {"iron": 3},
}

IMPLEMENTED = {"recon_area", "analyze_module", "recon_scan", "raid_point", "breach",
               "solve", "vault", "siege_engine", "fortify", "deploy_honeypot",
               "build_outpost", "upgrade_point", "garrison", "repair", "maintain_vault",
               "migrate_vault",
               "implant_resident", "exfiltrate", "threat_hunt",
               "influence_ops", "counter_influence",
               "trace_follow", "counter_recon", "probe", "ambush", "fortify_wall",
               "build_supply_route", "abandon", "watchtower", "reinforce", "last_stand",
               "team_msg"}


def _fail(code: str, hint: str = "") -> dict:
    out = {"ok": False, "code": code, "data": {}}
    if hint:
        out["hint"] = hint
    return out


def _ok(**data) -> dict:
    return {"ok": True, "code": "OK", "data": data}


def quota_available(team: Team, agent, cost: float) -> bool:
    with team.quota_lock:
        return agent.remaining + team.pool >= float(cost)


def _spend_quota(team: Team, agent, skill: str, cost: float | None = None) -> bool:
    amount = float(COST[skill] if cost is None else cost)
    units = int(round(amount * 2))
    if units < 0 or abs(amount * 2 - units) > 1e-9:
        return False
    with team.quota_lock:
        available_units = int(round(max(0.0, agent.remaining) * 2)) + int(round(max(0.0, team.pool) * 2))
        if available_units < units:
            return False
        base_units = min(int(round(max(0.0, agent.remaining) * 2)), units)
        pool_units = units - base_units
        agent.used = round(agent.used + units / 2, 4)
        team.pool = round(team.pool - pool_units / 2, 4)
        return True


def _spend_res(team: Team, skill: str) -> bool:
    need = RES_COST.get(skill, {})
    if any(team.resources.get(k, 0) < v for k, v in need.items()):
        return False
    for k, v in need.items():
        team.resources[k] -= v
    return True


REQUIRED_PARAMS = {
    "analyze_module": ("pointId",), "raid_point": ("pointId",),
    "breach": ("pointId",), "solve": ("sessionId",),
    "vault": ("pointId",), "siege_engine": ("pointId",),
    "build_outpost": ("pointId",), "upgrade_point": ("pointId",),
    "fortify": ("pointId",), "repair": ("pointId",),
    "garrison": ("pointId",), "maintain_vault": (),
}


def _validate_before_charge(st: MatchState, team: Team, agent, skill: str,
                            params: dict) -> dict | None:
    if any(not params.get(key) for key in REQUIRED_PARAMS.get(skill, ())):
        return _fail("400_PARAMS")
    if skill == "build_outpost":
        point = st.points.get(params.get("pointId"))
        if point and point.owner is not None:
            return _fail("409_OWNED", "该据点已有归属，无法建点")
        if point and point.durability <= 0:
            return _fail("410_RUINED", "据点已毁，需修复或另择")
        max_star = 1 if agent.role == "scout" else 2
        if point and point.star > max_star:
            return _fail("423_STAR_TOO_HIGH",
                         f"{agent.role} 只能建 ≤{max_star}★")
        if point and point.militia > 0:
            return _fail("409_MILITIA", "守军未清")
        if point and not rules.coverage_ready(st.cfg, point, team.id, "build_coverage"):
            return _fail("410_NEED_COVERAGE",
                         f"情报覆盖不足，需 ≥{st.cfg['analysis']['build_coverage']}，先 analyze_module")
    if skill == "recon_area" and team.map_revealed:
        return _fail("410_PRECOND")
    need = RES_COST.get(skill, {})
    if any(team.resources.get(key, 0) < value for key, value in need.items()):
        return _fail("PRECOND_RESOURCE")
    return None


def _restore_charge(team: Team, agent, quota_state: tuple[float, float],
                    resources: dict) -> None:
    with team.quota_lock:
        agent.used, team.pool = quota_state
    team.resources.clear()
    team.resources.update(resources)


def _drop_supply(st: MatchState, point: Point) -> None:
    """据点易主/弃守时，双向补给线一并作废。"""
    for qid in list(point.supply):
        q = st.points.get(qid)
        if q and point.id in q.supply:
            q.supply.remove(point.id)
    point.supply.clear()


def _transfer(st: MatchState, point: Point, new_owner: str | None, cause: str) -> None:
    old = point.owner
    point.owner = new_owner
    _drop_supply(st, point)
    st.log("POINT_STATE_CHANGED", {"pointId": point.id, "from": old, "to": new_owner, "cause": cause})
    loser = st.teams.get(old) if old else None
    if loser and loser.id != new_owner:
        _vault_shock(st, loser, point.id, cause)
    winner = st.teams.get(new_owner) if new_owner else None
    if winner and rules.vault_can_host(st.cfg, point):
        maybe_mount_vault(st, winner, point.id)


def _vault_shock(st: MatchState, team: Team, point_id: str, cause: str) -> None:
    """宿主/迁移端点失守：操作系统关机，领地柜瞬间连不上，整队立即淘汰。

    不走 3.5 宽限：命中宿主或迁移中端点，当场 alive=false。
    """
    mig = team.vault_migration
    hit_host = team.host_point == point_id
    hit_transit = bool(mig and point_id in (mig.get("from"), mig.get("to")))
    if not team.alive or not (hit_host or hit_transit):
        return
    # 迁移中领地柜在途：任一端点失守都算被截断
    reason = "vault_intercepted" if hit_transit else "host_lost"
    team.host_point = None
    team.vault_migration = None
    team.alive = False
    st.log("VAULT_LOST", {"team": team.id, "pointId": point_id, "cause": cause,
                          "reason": reason}, team_id=team.id)
    st.log("TEAM_ELIMINATED", {"team": team.id, "reason": reason,
                               "pointId": point_id, "cause": cause}, team_id=team.id)


def maybe_mount_vault(st: MatchState, team: Team, preferred: str | None = None) -> bool:
    """领地柜自动挂载：本队首次获得 3★+ 容器时挂上唯一宿主。

    已有宿主或迁移中则不动（单宿主）；返回是否发生了挂载。
    """
    if not team.alive or team.host_point or team.vault_migration:
        return False
    pid = preferred
    p = st.points.get(pid) if pid else None
    if not p or p.owner != team.id or not rules.vault_can_host(st.cfg, p):
        candidates = [q for q in st.points.values()
                      if q.owner == team.id and rules.vault_can_host(st.cfg, q)]
        p = max(candidates, key=lambda q: (q.star, q.id)) if candidates else None
    if not p:
        return False
    team.host_point = p.id
    st.log("VAULT_MOUNTED", {"team": team.id, "pointId": p.id, "star": p.star},
           team_id=team.id)
    return True


def _score(st: MatchState, team: Team, category: str, delta: float, reason: str) -> None:
    granted = st.award(team, float(delta), reason)
    st.log("SCORE_APPLIED", {"team": team.id, "category": category, "delta": granted,
                             "requested": delta,
                             "capped": granted < float(delta) - 1e-9,
                             "reason": reason},
           team_id=team.id)


def apply_verified_capture(st: MatchState, team: Team, *, point_id: str, receipt_id: str,
                           reward_id: str | None, flag_id: str, score: float) -> dict:
    """verified 裁判 PASS 后把奖励映射到沙盘：积分入账 + 据点占领。

    只由可信网关在 RewardLedger 发奖后调用（非 Agent 请求路径）：
    - 积分走 _score，受赛季日预算约束并产生 SCORE_APPLIED 审计事件；
    - 据点：无主且未毁 → 直接占领（等价 build_outpost 的归属变更，但不扣配额/资源）；
      有主或已毁 → 只计分，并在事件里注明 cause，不强行易主；
      占点已达上限 → 只计分，记 cause=cap。
    - 回执/奖励 ID 写进 POINT_STATE_CHANGED 与 VERIFIED_CAPTURE_APPLIED，供审计回放。
    """
    p = st.points.get(point_id)
    outcome = {"scored": True, "captured": False, "pointId": point_id, "cause": ""}
    if p is None:
        outcome["cause"] = "unknown_point"
    elif p.owner == team.id:
        outcome["cause"] = "already_owned"
    elif p.owner is not None:
        outcome["cause"] = "owned_by_other"
    elif p.durability <= 0:
        outcome["cause"] = "ruined"
    elif len(st.owned(team.id)) >= int(st.cfg["container"]["max_owned_per_team"]):
        outcome["cause"] = "cap"
    else:
        _transfer(st, p, team.id, "verified_capture")
        p.militia = 0
        p.breached = False
        team.ever_owned = True
        p.durability = max(int(p.max_durability * 0.5), 50)
        p.fortify = max(p.fortify, 1)
        outcome["captured"] = True
        outcome["cause"] = "verified_capture"
    _score(st, team, "verified_capture", score, f"verified {flag_id} {point_id}")
    st.log("VERIFIED_CAPTURE_APPLIED", {"pointId": point_id, "flagId": flag_id,
                                         "receiptId": receipt_id, "rewardId": reward_id,
                                         "score": score, "captured": outcome["captured"],
                                         "cause": outcome["cause"]},
           team_id=team.id)
    return outcome


def _attribution(st: MatchState, team: Team, point: Point, kind: str) -> bool:
    """归因判定：动作越张扬越容易被追溯，被归因则行动方扣分、防守方得分。"""
    cfg = st.cfg.get("attribution")
    defender = st.teams.get(point.owner) if point.owner else None
    if not cfg or not defender or defender.id == team.id or not defender.alive:
        return False
    if st.rng.random() >= float(cfg.get(f"{kind}_rate", 0)):
        return False
    penalty = float(cfg.get("penalty", 0))
    bonus = float(cfg.get("bonus", 0))
    _score(st, team, "attribution", -penalty, f"{kind} attributed {point.id}")
    _score(st, defender, "attribution", bonus, f"{kind} by {team.id}")
    team.attributed += 1
    st.log("ATTRIBUTION_HIT", {"pointId": point.id, "action": kind, "attacker": team.id,
                               "defender": defender.id, "penalty": penalty, "bonus": bonus},
           team_id=team.id)
    return True


def _decoy_cfg(st: MatchState, point: Point) -> dict:
    """0★ 高危区专属诱饵参数；其余星级返回空。"""
    if point.star != 0:
        return {}
    return ((st.cfg["point"].get("danger_zone") or {}).get("decoy") or {})


def _spring_decoy(st: MatchState, team: Team, agent, point: Point) -> bool:
    """神兵坛的残破工事诱饵：未试探识破时触发，消耗一枚诱饵并反噬进攻方。"""
    cfg = _decoy_cfg(st, point)
    if not cfg or point.honeypots <= 0 or team.trap_found.get(point.id):
        return False
    if st.rng.random() >= float(cfg.get("raid_trigger", 0.5)):
        return False
    point.honeypots -= 1
    penalty = float(cfg.get("penalty", 6))
    quota_loss = float(cfg.get("quota_loss", 1))
    if not _spend_quota(team, agent, "__decoy__", quota_loss):
        return False
    team.attributed += 1
    _score(st, team, "decoy", -penalty, f"decoy {point.id}")
    defender = st.teams.get(point.owner) if point.owner else None
    if defender and defender.id != team.id:
        _score(st, defender, "decoy", float(cfg.get("bonus", 8)), f"decoy {point.id}")
    st.log("DANGER_DECOY_TRIGGERED", {"pointId": point.id, "decoyLeft": point.honeypots,
                                      "penalty": penalty, "quotaLoss": quota_loss,
                                      "defender": defender.id if defender else None},
           team_id=team.id, agent_id=agent.id)
    return True


def perform(st: MatchState, team: Team, agent, skill: str, params: dict) -> dict:
    if skill not in ROLE:
        return _fail("UNKNOWN_SKILL")
    if agent.role not in ROLE[skill]:
        st.log("AUTH_DENIED", {"agent": agent.id, "skill": skill, "reason": "role"}, team_id=team.id,
               agent_id=agent.id)
        return _fail("403_ROLE")
    # 阶段门禁：开局只有斥候可行动；轴心角色随据点升星逐级解锁
    # 队内通讯不受阶段锁：三人协同需要随时能沟通
    if skill != "team_msg" and not rules.role_unlocked(st.cfg, team, st.points, agent.role):
        need = int(st.cfg["stage"]["roles"].get(agent.role, 0))
        cur = rules.stage(st.cfg, team, st.points)
        st.log("LOCKED", {"agent": agent.id, "skill": skill, "role": agent.role,
                          "stage": cur,
                          "needStage": need},
               team_id=team.id, agent_id=agent.id)
        return _fail("423_LOCKED",
                     f"角色 {agent.role} 需 stage {need}，当前 stage {cur}。"
                     f"解锁路径：由斥候 build_outpost 建 1★ 据点，再 upgrade_point 升星到 2★ 解锁 stage 1"
                     f"（司工/锐士可用）；升到 3★ 解锁 stage 2（破防链）")
    # 攻坚系：3★ 阶段前全部锁定
    if skill in BREACH_SKILLS and not rules.breach_unlocked(st.cfg, team, st.points):
        st.log("LOCKED", {"agent": agent.id, "skill": skill,
                          "stage": rules.stage(st.cfg, team, st.points),
                          "needStage": int(st.cfg["stage"]["breach_min_stage"]),
                          "reason": "breach"}, team_id=team.id, agent_id=agent.id)
        return _fail("423_LOCKED")
    if skill not in IMPLEMENTED:
        return _fail("NOT_IMPLEMENTED")
    params = params or {}
    precondition = _validate_before_charge(st, team, agent, skill, params)
    if precondition:
        return precondition
    quota_state = (agent.used, team.pool)
    resources = dict(team.resources)
    if not _spend_quota(team, agent, skill):
        st.log("QUOTA_DENIED", {"agent": agent.id, "requested": COST[skill], "reason": "insufficient"},
               team_id=team.id, agent_id=agent.id)
        return _fail("402_QUOTA")
    if not _spend_res(team, skill):
        _restore_charge(team, agent, quota_state, resources)
        return _fail("PRECOND_RESOURCE")

    fn = globals()[f"do_{skill}"]
    result = fn(st, team, agent, params)
    if not result.get("ok"):
        _restore_charge(team, agent, quota_state, resources)
    return result


# ---------------- 搜 ----------------

def do_recon_area(st: MatchState, team: Team, agent, params: dict) -> dict:
    """全盘扫雾：一次性点亮地图，之后才可逐模块分析容器。"""
    if team.map_revealed:
        return _fail("410_PRECOND")
    team.map_revealed = True
    stars: dict[str, int] = {}
    for p in st.points.values():
        stars[str(p.star)] = stars.get(str(p.star), 0) + 1
    st.log("MAP_REVEALED", {"points": len(st.points), "stars": stars,
                            "analyzable": int(team.analysis_tier)},
           team_id=team.id, agent_id=agent.id)
    return _ok(points=len(st.points), stars=stars)


def do_analyze_module(st: MatchState, team: Team, agent, params: dict) -> dict:
    """持续分析容器：覆盖度按模块份额累加，封顶后记为「首次掌握」。

    覆盖度会衰减，掉到模块阈值以下则该模块重新失察，需要再次侦察维持。
    """
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or not team.map_revealed:
        return _fail("410_PRECOND")
    if p.star > team.analysis_tier:
        st.log("LOCKED", {"agent": agent.id, "skill": "analyze_module", "pointId": pid,
                          "star": p.star, "tier": team.analysis_tier}, team_id=team.id,
               agent_id=agent.id)
        return _fail("423_LOCKED")
    cap = rules.coverage_cap(st.cfg)
    before = rules.analyzed_count(st.cfg, p, team.id)
    cur = rules.coverage(st.cfg, p, team.id)
    if before >= len(p.modules) or cur >= cap - 1e-6:
        return _fail("410_PRECOND")
    gain = cap / max(1, len(p.modules))
    p.cover[team.id] = min(cap, cur + gain)
    p.cover_tick[team.id] = st.tick
    after = rules.analyzed_count(st.cfg, p, team.id)
    module = p.modules[max(0, after - 1)]
    _score(st, team, "analysis", st.cfg["score"]["analysis_module"],
           f"module {pid}:{module['key']}")
    st.log("MODULE_EXPOSED", {"pointId": pid, "module": module["key"], "name": module["name"],
                              "coverage": round(p.cover[team.id], 1),
                              "exposed": after, "total": len(p.modules)},
           team_id=team.id, agent_id=agent.id)
    data = {"pointId": pid, "module": module["key"], "coverage": round(p.cover[team.id], 1),
            "exposed": after, "total": len(p.modules), "complete": False}
    if p.cover[team.id] >= cap - 1e-6 and not rules.is_mastered(p, team.id):
        p.mastered.append(team.id)
        _score(st, team, "analysis_mastery", st.cfg["score"]["analysis_mastery"], f"mastered {pid}")
        team.mastered_by_star[p.star] = team.mastered_by_star.get(p.star, 0) + 1
        st.log("ANALYSIS_MASTERED", {"pointId": pid, "star": p.star, "modules": len(p.modules),
                                     "coverage": cap,
                                     "masteredByStar": team.mastered_by_star[p.star],
                                     "tier": team.analysis_tier},
               team_id=team.id, agent_id=agent.id)
        before_tier = team.analysis_tier
        need = int(st.cfg["analysis"]["unlock_per_star"])
        if (p.star == before_tier and team.mastered_by_star[p.star] >= need
                and before_tier < int(st.cfg["analysis"]["tier_max"])):
            team.analysis_tier = before_tier + 1
            st.log("ANALYSIS_UNLOCKED", {"fromTier": before_tier, "toTier": team.analysis_tier},
                   team_id=team.id, agent_id=agent.id)
        data["complete"] = True
        data["tier"] = team.analysis_tier
    return _ok(**data)


def do_recon_scan(st: MatchState, team: Team, agent, params: dict) -> dict:
    """旧版情报侦察：保留供兼容，主流程改用逐模块分析。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner == team.id:
        return _fail("410_PRECOND")
    cur = team.intel.get(pid, 0)
    if cur >= 3:
        return _fail("410_PRECOND")
    # 诱饵会投喂假情报：看到的等级不涨，却以为侦察成功；0★ 高危区诱饵更逼真
    rate = float(st.cfg["honeypot"]["fake_intel_rate"])
    decoy = _decoy_cfg(st, p)
    if decoy:
        rate = float(decoy.get("fake_intel_rate", rate))
    fake = p.honeypots > 0 and st.rng.random() < rate
    if not fake:
        team.intel[pid] = cur + 1
        _score(st, team, "intel", st.cfg["score"]["recon_level"], f"recon {pid}")
    st.log("RECON_SCAN", {"pointId": pid, "fromLevel": cur, "toLevel": team.intel.get(pid, 0),
                          "protect": rules.protection(st.cfg, p.star)["name"],
                          "suspected": bool(p.honeypots), "fake": fake},
           team_id=team.id, agent_id=agent.id)
    return _ok(level=team.intel.get(pid, 0), fake=fake)


# ---------------- 打 ----------------

def do_raid_point(st: MatchState, team: Team, agent, params: dict) -> dict:
    """袭扰：压制产出、磨掉耐久；对中立据点则清剿守军（清空后才可建前哨）。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p:
        return _fail("404_POINT", "据点不存在")
    if p.owner == team.id:
        return _fail("409_OWN_POINT", "不能袭扰本方据点")
    if not rules.coverage_ready(st.cfg, p, team.id, "raid_coverage"):
        return _fail("410_NEED_COVERAGE",
                     f"情报覆盖不足，需 ≥{st.cfg['analysis']['raid_coverage']}，先 analyze_module")
    if p.owner is None:
        # 中立守军：每时辰只能清剿一批，清空后地块才暴露给建点
        if p.militia <= 0:
            return _fail("410_NO_MILITIA", "守军已清空，可直接 build_outpost")
        if p.raid_tick == st.tick:
            return _fail("429_COOLDOWN", "本时辰已清剿过，下一时辰再来")
        p.raid_tick = st.tick
        # 神兵坛残破工事：未识破诱饵则清剿失败，反被折损
        if _spring_decoy(st, team, agent, p):
            return _ok(pointId=pid, militia=p.militia, trapped=True)
        p.militia -= 1
        _score(st, team, "militia", st.cfg["score"]["militia_clear"], f"militia {pid}")
        st.log("MILITIA_CLEARED", {"pointId": pid, "remaining": p.militia},
               team_id=team.id, agent_id=agent.id)
        return _ok(pointId=pid, militia=p.militia)
    if p.raid_tick == st.tick:
        return _fail("429_COOLDOWN")
    p.raid_tick = st.tick
    # 公开行动会被记下来源，供守方「追踪」溯源
    p.raid_by = team.id
    p.raid_by_tick = st.tick
    before = p.durability
    # 神兵坛残破工事：诱饵顶替一次袭扰，进攻方白耗配额并扣分
    if _spring_decoy(st, team, agent, p):
        return _ok(pointId=pid, durability=before, trapped=True)
    # 地形折减：林地/山地便于藏兵设伏，袭扰效果下降
    raid_mult = 0.3 * rules.terrain_raid(st.cfg, p)
    p.durability = max(1, int(p.durability * (1 - raid_mult)))
    _score(st, team, "raid", st.cfg["score"]["raid_hit"], f"raid {pid}")
    st.log("POINT_RAIDED", {"pointId": pid, "durabilityAfter": p.durability, "outputBlockedTicks": 1,
                            "terrain": p.terrain, "raidMult": round(raid_mult, 2)},
           team_id=team.id, agent_id=agent.id)
    # 伏击：守方预伏，袭扰被反制——耐久不减，行动方反而暴露并扣分
    ambushed = p.ambush
    if ambushed:
        p.ambush = False
        p.durability = before
        defender = st.teams.get(p.owner)
        penalty = float(st.cfg["tactics"]["ambush_penalty"])
        team.attributed += 1
        _score(st, team, "ambush", -penalty, f"ambushed {pid}")
        if defender:
            _score(st, defender, "ambush", st.cfg["score"]["ambush"], f"ambush {pid}")
        st.log("AMBUSH_HIT", {"pointId": pid, "attacker": team.id, "owner": p.owner,
                              "penalty": penalty}, team_id=p.owner or team.id, agent_id=agent.id)
    else:
        _attribution(st, team, p, "raid")
    return _ok(pointId=pid, durability=p.durability, ambushed=ambushed)


# ---------------- 拆 ----------------

def do_siege_engine(st: MatchState, team: Team, agent, params: dict) -> dict:
    """攻城器械：本 Tick 对该点攻坚 AI +15（同队每点每 Tick 一次）。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.star < 2 or p.owner == team.id \
            or not rules.coverage_ready(st.cfg, p, team.id, "raid_coverage"):
        return _fail("410_PRECOND")
    if p.siege == team.id:
        return _fail("410_PRECOND")
    p.siege = team.id
    st.log("SIEGE_DEPLOYED", {"pointId": pid, "bonus": st.cfg["combat"]["siege_engine_bonus"]},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid)


def do_breach(st: MatchState, team: Team, agent, params: dict) -> dict:
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner == team.id \
            or not rules.coverage_ready(st.cfg, p, team.id, "breach_coverage"):
        return _fail("410_PRECOND")
    if p.id == "p00":
        if not any(q.owner == team.id and q.id in p.neighbors for q in st.points.values()):
            return _fail("410_NEED_FOOTHOLD", "攻入大城前，必须控制至少一个相邻据点建立内网立足点")
        if rules.coverage(st.cfg, p, team.id) < rules.coverage_cap(st.cfg):
            return _fail("410_NEED_CAPITAL_INTEL", "大城攻坚需完成全量情报分析")
        if p.siege != team.id:
            return _fail("410_NEED_SIEGE", "大城攻坚必须先部署攻城器械")
        if any(s["team"] == team.id and s["pointId"] == pid for s in st.sessions.values()):
            return _fail("409_SESSION_EXISTS", "已有大城攻坚会话，请继续 solve")
    level = rules.effective_intel(team, p, st.cfg)
    p.raid_by = team.id
    p.raid_by_tick = st.tick
    multi = 1 + sum(1 for s in st.sessions.values() if s["pointId"] == pid and s["team"] != team.id)
    ai = rules.breach_ai(st.cfg, team, st.points, p, level, multi, siege=p.siege == team.id)
    if ai < rules.attack_power(st.cfg, level, multi, siege=p.siege == team.id):
        st.log("RIVER_CROSSING", {"pointId": pid, "penalty": st.cfg["map"]["river_cross_penalty"],
                                  "terrain": p.terrain}, team_id=team.id, agent_id=agent.id)
    df = rules.df_total(p, st.cfg)
    layers = rules.layer_count(p, st.cfg)
    k = rules.capacity(ai, df, layers, st.cfg)
    sid = st.new_session_id()
    limit = int(st.cfg["breach_session"]["duration_min"]) * 60
    st.sessions[sid] = {"sessionId": sid, "team": team.id, "pointId": pid, "ai": ai,
                        "df": df, "layers": layers, "capacity": k, "done": 0, "elapsed": 0,
                        "limit": limit, "capacityUsed": 0}
    if pid == "p00":
        st.sessions[sid].update(capital=True,
                                stages=list(st.cfg["breach_session"]["capital_stages"]))
    st.log("BREACH_STARTED", {"pointId": pid, "sessionId": sid, "capacityK": k, "ai": ai, "df": df,
                              "protect": rules.protection(st.cfg, p.star)["name"]},
           team_id=team.id, agent_id=agent.id)
    return _ok(sessionId=sid, capacityK=k, layers=layers)


def _expire_session(st: MatchState, sid: str, team: Team, agent, reason: str) -> None:
    s = st.sessions.get(sid)
    if not s:
        return
    st.log("SESSION_EXPIRED", {"sessionId": sid, "layersCleared": s["done"],
                               "capacityK": s["capacity"], "reason": reason},
           team_id=team.id, agent_id=agent.id)
    del st.sessions[sid]


def do_solve(st: MatchState, team: Team, agent, params: dict) -> dict:
    sid = params["sessionId"]
    s = st.sessions.get(sid)
    if not s or s["team"] != team.id:
        return _fail("423_LOCKED")
    p = st.points[s["pointId"]]
    if s.get("capital"):
        if p.owner == team.id or p.durability <= 0:
            _expire_session(st, sid, team, agent, "target_changed")
            return _fail("410_PRECOND", "大城归属或运行状态已变化")
        if not any(q.owner == team.id and q.id in p.neighbors for q in st.points.values()):
            _expire_session(st, sid, team, agent, "foothold_lost")
            return _fail("410_NEED_FOOTHOLD", "大城攻坚中断：相邻内网立足点已失守")
        if rules.coverage(st.cfg, p, team.id) < rules.coverage_cap(st.cfg):
            return _fail("410_NEED_CAPITAL_INTEL", "请先补全大城情报，再继续攻坚")
        if s.get("capacityUsed", 0) >= s["capacity"]:
            return _fail("429_STAGE_WINDOW", "本时辰阶段推进额度已用完，下时辰继续")
    # 门票：本时辰最多推进 capacity 层；未打穿则进度延续到下一时辰，超时作废
    if not s.get("capital") and s.get("capacityUsed", 0) >= s["capacity"]:
        return _fail("429_STAGE_WINDOW", "本时辰推进额度已用完，下时辰继续")
    idx = s["done"]
    p_layer = rules.layer_success_prob(s["ai"], rules.layer_df(p, st.cfg, idx), st.cfg,
                                       opened=s["done"])
    passed = st.rng.random() < p_layer
    s["capacityUsed"] = s.get("capacityUsed", 0) + 1
    s["elapsed"] += 20 if passed else int(st.cfg["breach_session"]["fail_penalty_sec"])
    st.log("LAYER_RESOLVED", {"sessionId": sid, "layer": f"L{idx + 1}", "passed": passed,
                              "elapsedSec": s["elapsed"]}, team_id=team.id, agent_id=agent.id)
    if s.get("capital"):
        st.log("CAPITAL_STAGE_RESOLVED", {"sessionId": sid, "pointId": p.id,
                                          "stage": idx + 1, "name": s["stages"][idx],
                                          "passed": passed}, team_id=team.id, agent_id=agent.id)
    if passed:
        s["done"] += 1
        if s["done"] >= s["layers"]:
            p.breached = True
            team.breach_count += 1
            _score(st, team, "breach", st.cfg["score"]["breach_success"], f"breach {p.id}")
            st.log("BREACH_SUCCEEDED", {"pointId": p.id, "sessionId": sid, "layers": s["layers"]},
                   team_id=team.id, agent_id=agent.id)
            _attribution(st, team, p, "breach")
            del st.sessions[sid]
            return _ok(passed=True, breached=True)
    else:
        # 失败退回上一层（§3.8.4）
        s["done"] = max(0, s["done"] - 1)
    if s["elapsed"] >= s["limit"]:
        _expire_session(st, sid, team, agent, "timeout")
        return _ok(passed=passed, breached=False, expired=True)
    return _ok(passed=passed, breached=False)


def do_vault(st: MatchState, team: Team, agent, params: dict) -> dict:
    pid = params["pointId"]
    mode = params.get("mode", "loot")
    p = st.points.get(pid)
    if not p or not p.breached or p.owner == team.id \
            or mode not in ("loot", "raze", "extract", "seize"):
        return _fail("410_PRECOND")
    loot: dict[str, int] = {}
    files = 0
    if mode == "extract":
        files = p.star
        team.intel_files += files
        before = team.intel_level
        team.intel_level = min(int(st.cfg["intel"]["max_level"]),
                               team.intel_files // int(st.cfg["intel"]["files_per_level"]))
        if team.intel_level > before:
            _score(st, team, "intel_level",
                   st.cfg["score"]["intel_level"] * (team.intel_level - before),
                   f"intel Lv{team.intel_level}")
        _score(st, team, "intel", st.cfg["score"]["intel_extract"] * files, f"extract {pid}")
        p.breached = False
        p.durability = max(1, int(p.durability * 0.3))
        st.log("INTEL_EXTRACTED", {"pointId": pid, "files": files, "totalFiles": team.intel_files,
                                   "level": team.intel_level}, team_id=team.id, agent_id=agent.id)
    elif mode == "raze":
        p.stock = {k: 0 for k in p.stock}
        # 据点被焚毁，潜伏节点与叙事影响一并失效
        p.implants.clear()
        p.influence.clear()
        team.raze_count += 1
        _attribution(st, team, p, "raze")
        _transfer(st, p, None, "vault_raze")
        p.militia = 0
        p.durability = 0
        p.breached = False
        _score(st, team, "raze", st.cfg["score"]["raze_multiplier"] * p.star, f"raze {pid}")
    elif mode == "seize":
        # 易主：破防后整建制接管，据点保留三成耐久，防务与潜伏体系全部作废
        rate = st.cfg["resource"]["loot_rate"]["seize"]
        loot = {k: int(v * rate) for k, v in p.stock.items()}
        for k, v in loot.items():
            team.resources[k] = team.resources.get(k, 0) + v
            p.stock[k] -= v
        old = p.owner
        _transfer(st, p, team.id, "vault_seize")
        p.militia = 0
        p.breached = False
        p.durability = max(1, int(p.max_durability * 0.3))
        p.fortify = 0
        p.wall = False
        p.ambush = False
        p.garrison = 0
        p.siege = None
        p.honeypots = 0
        p.implants.clear()
        p.influence.clear()
        for sid in [sid for sid, s in st.sessions.items() if s["pointId"] == pid]:
            del st.sessions[sid]
        team.ever_owned = True
        _score(st, team, "capture", st.cfg["score"][f"capture_{p.star}star"], f"seize {pid}")
        st.log("POINT_CAPTURED", {"pointId": pid, "from": old, "to": team.id,
                                  "star": p.star, "loot": loot},
               team_id=team.id, agent_id=agent.id)
    else:
        rate = st.cfg["resource"]["loot_rate"]["loot"]
        loot = {k: int(v * rate) for k, v in p.stock.items()}
        for k, v in loot.items():
            team.resources[k] = team.resources.get(k, 0) + v
            p.stock[k] -= v
        p.breached = False
        p.durability = max(1, int(p.durability * 0.3))
        _score(st, team, "loot", sum(loot.values()) * st.cfg["score"]["loot_score_rate"] / 100.0,
               f"loot {pid}")
    # 掠夺「系统/服务器」：3★+ 容器必载系统，破防后按处置方式掉落镜像库存
    system_star = 0
    if (p.star >= rules.system_lootable_min_star(st.cfg)
            and p.star in rules.system_upgrade_targets(st.cfg)
            and mode in ("loot", "extract")):
        system_star = p.star
        team.systems[system_star] = team.systems.get(system_star, 0) + 1
        st.log("SYSTEM_LOOTED", {"pointId": pid, "star": system_star,
                                 "stock": {str(k): v for k, v in sorted(team.systems.items())}},
               team_id=team.id, agent_id=agent.id)
    st.log("VAULT_DISPOSED", {"pointId": pid, "mode": mode, "loot": loot, "files": files,
                              "systemStar": system_star},
           team_id=team.id, agent_id=agent.id)
    return _ok(mode=mode, loot=loot, files=files, systemStar=system_star,
               systems={str(k): v for k, v in sorted(team.systems.items())})


# ---------------- 建 ----------------

def do_build_outpost(st: MatchState, team: Team, agent, params: dict) -> dict:
    """建立前哨容器：只占空地/废墟，全队最多 2 个据点。

    2★ 以上中立据点带守军，必须先由锐士清剿（militia 归零）才能建点。
    """
    pid = params["pointId"]
    p = st.points.get(pid)
    cap = int(st.cfg["container"]["max_owned_per_team"])
    # 斥候起步只能建 1★，司工解锁后可建到 2★
    max_star = 1 if agent.role == "scout" else 2
    if not p:
        return _fail("404_POINT", "据点不存在")
    if p.owner is not None:
        return _fail("409_OWNED", "该据点已有归属，无法建点")
    if p.durability <= 0:
        return _fail("410_RUINED", "据点已毁，需修复或另择")
    if p.star > max_star:
        return _fail("423_STAR_TOO_HIGH",
                     f"{agent.role} 只能建 ≤{max_star}★；3★ 以上走破防链，或派司工建 2★")
    if p.militia > 0:
        return _fail("409_MILITIA", f"守军 {p.militia} 股未清，先派锐士 raid_point 清剿")
    if not rules.coverage_ready(st.cfg, p, team.id, "build_coverage"):
        return _fail("410_NEED_COVERAGE",
                     f"情报覆盖不足，需 ≥{st.cfg['analysis']['build_coverage']}，先 analyze_module")
    if len(st.owned(team.id)) >= cap:
        return _fail("409_CAP", f"占点已达上限 {cap}，先 abandon 弃点腾位")
    p.owner = team.id
    p.militia = 0
    p.breached = False
    team.ever_owned = True
    p.durability = max(int(p.max_durability * 0.5), 50)
    p.fortify = max(p.fortify, 1)
    st.log("OUTPOST_BUILT", {"pointId": pid, "owned": len(st.owned(team.id)), "cap": cap,
                             "df": rules.df_total(p, st.cfg)},
           team_id=team.id, agent_id=agent.id)
    _score(st, team, "build", st.cfg["score"]["build_outpost"], f"build {pid}")
    return _ok(pointId=pid, owned=len(st.owned(team.id)))


def do_upgrade_point(st: MatchState, team: Team, agent, params: dict) -> dict:
    """据点升星：斥候 1★→2★（不耗系统）；司工 2★→3★/4★ 需消耗掠夺来的「系统」。

    目标星级由 params.targetStar 指定（缺省取下一个可升星级）；升星后即成领地据点，
    受每队 stronghold_max 上限约束，并在首次 3★+ 时自动挂载领地柜。
    """
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or not rules.can_upgrade(st.cfg, p):
        return _fail("410_PRECOND")
    target = params.get("targetStar")
    target_star = int(target) if target is not None else p.star + 1
    if agent.role == "scout" and p.star != 1:
        return _fail("423_LOCKED")
    if agent.role == "builder" and p.star < 2:
        return _fail("410_PRECOND")
    # 系统升星（2★→3★/4★）：必须持有目标星级的系统镜像
    if target_star > 2:
        if target_star not in rules.system_upgrade_targets(st.cfg):
            return _fail("423_INVALID_TARGET", f"目标星级 {target_star} 不可升，可选 "
                                               f"{rules.system_upgrade_targets(st.cfg)}")
        if target_star <= p.star:
            return _fail("410_PRECOND", f"目标星级需高于当前 {p.star}★")
        if team.systems.get(target_star, 0) < rules.system_required_for(st.cfg, target_star):
            have = team.systems.get(target_star, 0)
            return _fail("410_NO_SYSTEM",
                         f"缺少 {target_star}★ 系统镜像（现有 {have}）。"
                         f"先破防并 vault(mode=loot/extract) 3★+ 容器掠夺系统")
        held = [q for q in st.owned(team.id) if q.star in (3, 4) and q.id != p.id]
        if len(held) >= rules.stronghold_max(st.cfg):
            return _fail("409_STRONGHOLD_CAP",
                         f"升星据点已达上限 {rules.stronghold_max(st.cfg)}，"
                         f"需先 abandon 其他 3★+ 据点或迁移领地柜后弃守")
    cost = rules.upgrade_cost(st.cfg, p.star)
    need = {k: v for k, v in cost.items() if k != "quota"}
    if any(team.resources.get(k, 0) < v for k, v in need.items()):
        return _fail("PRECOND_RESOURCE")
    for k, v in need.items():
        team.resources[k] -= v
    # 消耗系统镜像（普通 1→2 升星不消耗）
    used_system = 0
    if target_star > 2:
        used_system = rules.system_required_for(st.cfg, target_star)
        team.systems[target_star] = team.systems.get(target_star, 0) - used_system
    before_stage = rules.stage(st.cfg, team, st.points)
    p.star = target_star
    spec = st.cfg["point"][SPEC_KEY[p.star]]
    p.max_durability = spec["durability"]
    p.durability = spec["durability"]
    p.breached = False
    p.fortify = 0
    p.modules = [{"idx": k, "key": f"M{k + 1}", "name": feat, "by": None}
                 for k, feat in enumerate(rules.module_names(st.cfg, p.star))]
    # 升星即换防：所有队伍已积累的覆盖度按保留比例回落
    keep = float(st.cfg["analysis"]["upgrade_reset"])
    p.cover = {tid: round(v * keep, 1) for tid, v in p.cover.items() if v > 0}
    st.log("POINT_UPGRADED", {"pointId": pid, "star": p.star, "cost": need,
                              "systemUsed": used_system, "df": rules.df_total(p, st.cfg)},
           team_id=team.id, agent_id=agent.id)
    _score(st, team, "upgrade", st.cfg["score"]["upgrade_point"], f"upgrade {pid}->{p.star}star")
    after_stage = rules.stage(st.cfg, team, st.points)
    if after_stage > before_stage:
        roles = [r for r, s in st.cfg["stage"]["roles"].items() if s == after_stage]
        st.log("STAGE_UNLOCKED", {"stage": after_stage, "roles": roles,
                                  "breach": after_stage >= int(st.cfg["stage"]["breach_min_stage"])},
               team_id=team.id, agent_id=agent.id)
    # 升到 3★+：本队首次获得合格容器，领地柜自动挂载
    if rules.vault_can_host(st.cfg, p):
        maybe_mount_vault(st, team, pid)
    return _ok(pointId=pid, star=p.star, stage=after_stage)


def do_migrate_vault(st: MatchState, team: Team, agent, params: dict) -> dict:
    """领地柜迁移：把服务器搬到己方其他 3★+ 容器。

    耗时 migration_ticks 个时辰；迁移窗口内任一端点失守即被截断，整队淘汰。
    """
    to_id = params.get("toId") or params.get("pointId")
    p = st.points.get(to_id)
    if not p:
        return _fail("404_POINT", "迁移目标据点不存在")
    if not team.host_point:
        return _fail("410_NO_HOST", "领地柜尚未挂载（本队还没有 3★ 以上容器）")
    if team.vault_migration:
        return _fail("409_MIGRATING",
                     f"迁移进行中（{team.vault_migration['from']} → {team.vault_migration['to']}，"
                     f"第 {team.vault_migration['end_tick']} 时辰到达）")
    if to_id == team.host_point:
        return _fail("409_SAME_POINT", "目标即当前宿主，无需迁移")
    if p.owner != team.id:
        return _fail("409_NOT_YOURS", "迁移目标必须是本方容器")
    if not rules.vault_can_host(st.cfg, p):
        return _fail("423_STAR_TOO_LOW",
                     f"仅 {rules.vault_min_star(st.cfg)}★ 以上容器可挂载领地柜，目标为 {p.star}★")
    end_tick = st.tick + rules.vault_migration_ticks(st.cfg)
    team.vault_migration = {"from": team.host_point, "to": to_id, "end_tick": end_tick}
    st.log("VAULT_MIGRATION_STARTED",
           {"team": team.id, "from": team.host_point, "to": to_id,
            "endTick": end_tick, "star": p.star},
           team_id=team.id, agent_id=agent.id)
    return _ok(fromId=team.host_point, toId=to_id, endTick=end_tick)

def do_fortify(st: MatchState, team: Team, agent, params: dict) -> dict:
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or p.fortify >= 3:
        return _fail("410_PRECOND")
    p.fortify += 1
    st.log("FORTIFIED", {"pointId": pid, "level": p.fortify, "df": rules.df_total(p, st.cfg)},
           team_id=team.id, agent_id=agent.id)
    return _ok(level=p.fortify)


def do_deploy_honeypot(st: MatchState, team: Team, agent, params: dict) -> dict:
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id:
        return _fail("410_PRECOND")
    # 0★ 高危区残破工事多，可布设更多诱饵
    max_cap = int(st.cfg["honeypot"]["max_per_point"])
    decoy = _decoy_cfg(st, p)
    if decoy:
        max_cap = int(decoy.get("max", max_cap))
    if p.honeypots >= max_cap:
        return _fail("410_PRECOND")
    p.honeypots += 1
    st.log("HONEYPOT_SET", {"pointId": pid, "count": p.honeypots}, team_id=team.id, agent_id=agent.id)
    return _ok(count=p.honeypots)


# ---------------- 守 ----------------

def do_garrison(st: MatchState, team: Team, agent, params: dict) -> dict:
    pid = params["pointId"]
    units = int(params.get("units", 1))
    p = st.points.get(pid)
    if not p or p.owner != team.id or units < 1 or p.garrison + units > 3:
        return _fail("410_PRECOND")
    if team.resources["food"] < 3 * units:
        return _fail("PRECOND_RESOURCE")
    team.resources["food"] -= 3 * units
    p.garrison += units
    st.log("GARRISONED", {"pointId": pid, "units": p.garrison, "df": rules.df_total(p, st.cfg)},
           team_id=team.id, agent_id=agent.id)
    return _ok(units=p.garrison)


def do_repair(st: MatchState, team: Team, agent, params: dict) -> dict:
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id:
        return _fail("410_PRECOND")
    if p.durability >= p.max_durability and not p.breached:
        return _fail("410_PRECOND")
    p.durability = min(p.max_durability, p.durability + int(p.max_durability * 0.25))
    p.breached = False
    st.log("REPAIRED", {"pointId": pid, "durability": p.durability, "resetLayers": True},
           team_id=team.id, agent_id=agent.id)
    return _ok(durability=p.durability)


def do_maintain_vault(st: MatchState, team: Team, agent, params: dict) -> dict:
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id:
        return _fail("410_PRECOND")
    p.maintained = True
    st.log("MAINTAINED", {"pointId": pid, "corruptionDelay": 1}, team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid)


# ---------------- 伏：预置驻留 / 认知作战 ----------------

def do_implant_resident(st: MatchState, team: Team, agent, params: dict) -> dict:
    """预置驻留：在敌方据点埋一个长期静默节点，不改归属、不惊动守方。

    驻留只做两件事：拖慢对方情报衰减（持续外传），以及作为隐蔽外传的落脚点。
    """
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner in (None, team.id) or team.id in p.implants:
        return _fail("410_PRECOND")
    if not rules.covert_ready(st.cfg, p, team.id, "implant_coverage"):
        return _fail("410_PRECOND")
    p.implants[team.id] = {"tick": st.tick, "trace": 0, "last": -1}
    team.implanted += 1
    _score(st, team, "implant", st.cfg["score"]["implant"], f"implant {pid}")
    st.log("IMPLANT_PLANTED", {"pointId": pid, "owner": p.owner, "silent": True, "trace": 0},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid)


def do_exfiltrate(st: MatchState, team: Team, agent, params: dict) -> dict:
    """隐蔽外传：借着驻留慢速取走情报与少量物资；每次外传都会留下痕迹。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    imp = p.implants.get(team.id) if p else None
    if not imp or p.owner in (None, team.id) or imp.get("last") == st.tick:
        return _fail("410_PRECOND")
    cfg = st.cfg["covert"]
    imp["last"] = st.tick
    imp["trace"] = int(imp.get("trace", 0)) + int(cfg["exfil_trace"])

    files = 1
    team.intel_files += files
    before = team.intel_level
    team.intel_level = min(int(st.cfg["intel"]["max_level"]),
                           team.intel_files // int(st.cfg["intel"]["files_per_level"]))
    if team.intel_level > before:
        _score(st, team, "intel_level",
               st.cfg["score"]["intel_level"] * (team.intel_level - before),
               f"intel Lv{team.intel_level}")

    loot: dict[str, int] = {}
    for key, amount in cfg["exfil"].items():
        got = min(int(amount), int(p.stock.get(key, 0)))
        if got > 0:
            p.stock[key] = int(p.stock.get(key, 0)) - got
            team.resources[key] = team.resources.get(key, 0) + got
            loot[key] = got

    _score(st, team, "exfil", st.cfg["score"]["exfil"], f"exfil {pid}")
    st.log("EXFILTRATED", {"pointId": pid, "files": files, "totalFiles": team.intel_files,
                           "level": team.intel_level, "loot": loot, "trace": imp["trace"]},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, files=files, loot=loot, trace=imp["trace"])


def do_threat_hunt(st: MatchState, team: Team, agent, params: dict) -> dict:
    """威胁狩猎：主动搜本方据点里的潜伏节点，命中率随对方外传痕迹上升。

    防守的最高水平不是守门，而是假设已经被进来、主动去找。
    """
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or p.hunt_tick == st.tick:
        return _fail("410_PRECOND")
    p.hunt_tick = st.tick
    cfg = st.cfg["covert"]

    targets = len(p.implants)
    watch_bonus = float(st.cfg["tactics"]["watchtower_hunt_bonus"]) if p.watch else 0.0
    hits: list[tuple[str, float, int]] = []
    for tid in sorted(p.implants):
        imp = p.implants[tid]
        trace = int(imp.get("trace", 0))
        chance = min(0.95, rules.hunt_chance(st.cfg, trace) + watch_bonus)
        if st.rng.random() < chance:
            hits.append((tid, chance, trace))

    for tid, chance, trace in hits:
        del p.implants[tid]
        attacker = st.teams.get(tid)
        team.hunted += 1
        _score(st, team, "hunt", st.cfg["score"]["hunt"], f"hunt {pid}:{tid}")
        if attacker:
            attacker.attributed += 1
            _score(st, attacker, "attribution", -float(cfg["hunt_penalty"]),
                   f"implant found {pid}")
        st.log("IMPLANT_FOUND", {"pointId": pid, "attacker": tid, "trace": trace,
                                 "chance": round(chance, 2)},
               team_id=team.id, agent_id=agent.id)
    st.log("THREAT_HUNT", {"pointId": pid, "found": len(hits), "targets": targets},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, found=len(hits), targets=targets)


def do_influence_ops(st: MatchState, team: Team, agent, params: dict) -> dict:
    """认知影响：向敌方据点投放叙事，压低其产出并让「维持」失效，可被反制。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner in (None, team.id):
        return _fail("410_PRECOND")
    if not rules.covert_ready(st.cfg, p, team.id, "influence_coverage"):
        return _fail("410_PRECOND")
    cfg = st.cfg["covert"]
    until = st.tick + int(cfg["influence_ticks"])
    cur = p.influence.get(team.id)
    if cur and int(cur.get("until", 0)) >= until:
        return _fail("410_PRECOND")
    p.influence[team.id] = {"tick": st.tick, "until": until}
    team.influenced += 1
    _score(st, team, "influence", st.cfg["score"]["influence"], f"influence {pid}")
    st.log("INFLUENCE_STARTED", {"pointId": pid, "owner": p.owner, "until": until,
                                 "mult": float(cfg["output_mult"])},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, until=until)


def do_counter_influence(st: MatchState, team: Team, agent, params: dict) -> dict:
    """反制：清除本方据点上的认知影响，恢复产出与维护。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or not p.influence:
        return _fail("410_PRECOND")
    attackers = sorted(p.influence)
    p.influence.clear()
    _score(st, team, "counter", st.cfg["score"]["counter"], f"counter influence {pid}")
    st.log("INFLUENCE_COUNTERED", {"pointId": pid, "attackers": attackers},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, attackers=attackers)


# ---------------- 搜·战术：追踪 / 反侦察 / 试探 ----------------

def do_trace_follow(st: MatchState, team: Team, agent, params: dict) -> dict:
    """追踪：顺着本方据点被袭扰/破防的痕迹锁定行动方，取回一份情报。

    线索只能追一次；追完即消耗，避免反复刷分。
    """
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or not p.raid_by or p.raid_by == team.id:
        return _fail("410_PRECOND")
    attacker = p.raid_by
    p.raid_by = None
    p.raid_by_tick = -1
    files = int(st.cfg["tactics"]["trace_files"])
    team.intel_files += files
    before = team.intel_level
    team.intel_level = min(int(st.cfg["intel"]["max_level"]),
                           team.intel_files // int(st.cfg["intel"]["files_per_level"]))
    if team.intel_level > before:
        _score(st, team, "intel_level",
               st.cfg["score"]["intel_level"] * (team.intel_level - before),
               f"intel Lv{team.intel_level}")
    _score(st, team, "trace", st.cfg["score"]["trace"], f"trace {pid}->{attacker}")
    st.log("TRACE_FOLLOW", {"pointId": pid, "attacker": attacker, "files": files,
                            "level": team.intel_level}, team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, attacker=attacker, files=files)


def do_counter_recon(st: MatchState, team: Team, agent, params: dict) -> dict:
    """反侦察：针对本方据点，削掉敌方积累最深的覆盖度。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id:
        return _fail("410_PRECOND")
    cooldown = int(st.cfg["tactics"]["counter_recon_cooldown"])
    if st.tick - p.counter_tick < cooldown:
        return _fail("429_COOLDOWN")
    enemies = {tid: v for tid, v in p.cover.items() if tid != team.id and v > 0}
    if not enemies:
        return _fail("410_PRECOND")
    target, value = max(enemies.items(), key=lambda kv: (kv[1], kv[0]))
    cut = float(st.cfg["tactics"]["counter_recon_cut"])
    p.cover[target] = max(0.0, round(value - cut, 1))
    p.counter_tick = st.tick
    _score(st, team, "counter_recon", st.cfg["score"]["counter_recon"], f"counter recon {pid}")
    st.log("COUNTER_RECON", {"pointId": pid, "target": target, "from": value,
                             "to": p.cover[target]}, team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, target=target, coverage=p.cover[target])


def do_probe(st: MatchState, team: Team, agent, params: dict) -> dict:
    """试探：以低成本摸敌方据点是否布了诱饵，试得越多命中越高。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner == team.id:
        return _fail("410_PRECOND")
    cfg = st.cfg["honeypot"]
    scans = int(team.probed.get(pid, 0))
    chance = min(float(cfg["detect_max"]),
                 float(cfg["detect_base"]) + float(cfg["detect_per_scan"]) * scans)
    team.probed[pid] = scans + 1
    if p.honeypots <= 0:
        clean, found = True, False
    else:
        clean, found = False, st.rng.random() < chance
    if found:
        team.trap_found[pid] = True
        _score(st, team, "probe", st.cfg["score"]["probe"], f"probe {pid}")
    st.log("PROBE", {"pointId": pid, "probes": scans + 1, "chance": round(chance, 2),
                     "traps": p.honeypots if found else 0, "found": found, "clean": clean},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, found=found, clean=clean, traps=p.honeypots if found else 0)


# ---------------- 守·工事：伏击 / 城墙 / 补给 / 望楼 / 增援 / 死守 / 弃点 ----------------

def do_ambush(st: MatchState, team: Team, agent, params: dict) -> dict:
    """伏击：本方据点预伏，下一次被袭扰时反制，令攻方暴露并扣分。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or p.ambush:
        return _fail("410_PRECOND")
    p.ambush = True
    p.ambush_tick = st.tick
    st.log("AMBUSH_SET", {"pointId": pid}, team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid)


def do_fortify_wall(st: MatchState, team: Team, agent, params: dict) -> dict:
    """筑墙：一次性工事，直接抬高据点 DF。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or p.wall:
        return _fail("410_PRECOND")
    p.wall = True
    _score(st, team, "wall", st.cfg["score"]["wall"], f"wall {pid}")
    st.log("WALL_BUILT", {"pointId": pid, "df": rules.df_total(p, st.cfg)},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, df=rules.df_total(p, st.cfg))


def do_build_supply_route(st: MatchState, team: Team, agent, params: dict) -> dict:
    """修补给线：沿最短路连接两座本方据点，绕开敌控关隘，每时辰额外产粮。"""
    pid, qid = params["pointId"], params.get("toId")
    p, q = st.points.get(pid), st.points.get(qid) if qid else None
    limit = int(st.cfg["map"]["supply_route_max_len"])
    if (not p or not q or qid in p.supply or len(p.supply) >= limit):
        return _fail("410_PRECOND")
    plan = rules.supply_plan(st.cfg, st.points, team.id, pid, qid)
    if not plan["ok"]:
        st.log("SUPPLY_ROUTE_BLOCKED", {"pointId": pid, "to": qid, "reason": plan["reason"],
                                        "path": plan["path"], "cost": plan["cost"]},
               team_id=team.id, agent_id=agent.id)
        return _fail("410_PRECOND")
    p.supply.append(qid)
    q.supply.append(pid)
    _score(st, team, "supply", st.cfg["score"]["supply_route"], f"supply {pid}-{qid}")
    st.log("SUPPLY_ROUTE_BUILT", {"pointId": pid, "to": qid, "routes": len(p.supply),
                                  "food": st.cfg["tactics"]["supply_route_food"],
                                  "path": plan["path"], "cost": plan["cost"],
                                  "detour": plan["detour"]},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, to=qid)


def do_abandon(st: MatchState, team: Team, agent, params: dict) -> dict:
    """弃点：主动放弃据点，按比例回收库存，避免断粮时被腐化吞掉。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id:
        return _fail("410_PRECOND")
    mig = team.vault_migration
    if pid == team.host_point:
        return _fail("409_HOST_POINT", "宿主不能弃守：先 migrate_vault 把领地柜迁往其他 3★+ 容器")
    if mig and pid in (mig.get("from"), mig.get("to")):
        return _fail("409_HOST_POINT", "迁移端点不能弃守：领地柜正在途經该容器")
    rate = float(st.cfg["resource"]["abandon_recover"])
    recover = {k: int(v * rate) for k, v in p.stock.items()}
    for k, v in recover.items():
        team.resources[k] = team.resources.get(k, 0) + v
        p.stock[k] = 0
    _transfer(st, p, None, "abandon")
    p.durability = 0
    p.fortify = 0
    p.wall = False
    p.ambush = False
    p.garrison = 0
    p.honeypots = 0
    p.maintained = False
    p.implants.clear()
    p.influence.clear()
    _score(st, team, "abandon", st.cfg["score"]["abandon"], f"abandon {pid}")
    st.log("POINT_ABANDONED", {"pointId": pid, "recover": recover},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, recover=recover)


def do_watchtower(st: MatchState, team: Team, agent, params: dict) -> dict:
    """望楼：抬高本方据点的威胁狩猎命中率，专治潜伏。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or p.watch:
        return _fail("410_PRECOND")
    p.watch = True
    _score(st, team, "watchtower", st.cfg["score"]["watchtower"], f"watchtower {pid}")
    st.log("WATCHTOWER_BUILT", {"pointId": pid,
                                "bonus": st.cfg["tactics"]["watchtower_hunt_bonus"]},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid)


def do_reinforce(st: MatchState, team: Team, agent, params: dict) -> dict:
    """增援：向本方据点加派守军，上限高于常规驻守。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    units = int(st.cfg["tactics"]["reinforce_units"])
    cap = int(st.cfg["tactics"]["reinforce_max_garrison"])
    if not p or p.owner != team.id or p.garrison + units > cap:
        return _fail("410_PRECOND")
    p.garrison += units
    _score(st, team, "reinforce", st.cfg["score"]["reinforce"], f"reinforce {pid}")
    st.log("REINFORCED", {"pointId": pid, "units": p.garrison,
                          "df": rules.df_total(p, st.cfg)},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, units=p.garrison)


def do_last_stand(st: MatchState, team: Team, agent, params: dict) -> dict:
    """死守：本时辰内大幅提高据点 DF，结算后自动解除。"""
    pid = params["pointId"]
    p = st.points.get(pid)
    if not p or p.owner != team.id or p.last_stand:
        return _fail("410_PRECOND")
    p.last_stand = True
    _score(st, team, "last_stand", st.cfg["score"]["last_stand"], f"last stand {pid}")
    st.log("LAST_STAND", {"pointId": pid, "df": rules.df_total(p, st.cfg)},
           team_id=team.id, agent_id=agent.id)
    return _ok(pointId=pid, df=rules.df_total(p, st.cfg))


def do_team_msg(st: MatchState, team: Team, agent, params: dict) -> dict:
    """队内通讯：零配额，每队每时辰一条，进入对局叙事。"""
    text = str(params.get("text") or params.get("message") or "").strip()
    if not text:
        return _fail("410_PRECOND")
    if team.msg_tick == st.tick:
        return _fail("429_COOLDOWN")
    team.msg_tick = st.tick
    text = text[:int(st.cfg["collab"]["msg_max_chars"])]
    st.messages.append({"tick": st.tick, "team": team.id, "agent": agent.id, "text": text})
    st.log("TEAM_MSG", {"team": team.id, "text": text}, team_id=team.id, agent_id=agent.id)
    return _ok(text=text)
