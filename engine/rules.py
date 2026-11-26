"""战斗与状态公式：全部从 config 读取，不硬编码。"""
from __future__ import annotations

from .map import GATE_IDS, needs_crossing, path_through, shortest_path
from .state import Point, Team


def elimination_grace(cfg: dict) -> int:
    """据点归零后的宽限时辰数：连续 N 个时辰无据点即出局（规则 3.5）。"""
    return max(1, int((cfg.get("elimination") or {}).get("grace_ticks", 3)))


def elimination_requires_owned(cfg: dict) -> bool:
    """从未建点的队伍是否也参与淘汰倒计时；默认不参与（规则 1.3）。"""
    return bool((cfg.get("elimination") or {}).get("require_ever_owned", True))


def vault_min_star(cfg: dict) -> int:
    """领地柜可挂载的最低容器星级（规则：3★/4★ 容器才能挂服务器）。"""
    return int((cfg.get("vault") or {}).get("min_star", 3))


def vault_can_host(cfg: dict, point: Point) -> bool:
    """该据点是否为合格宿主容器：星级达到领地柜挂载门槛。"""
    return point.star >= vault_min_star(cfg)


def vault_migration_ticks(cfg: dict) -> int:
    """领地柜迁移耗时（时辰）：窗口期内任一端点失守即被截断。"""
    return max(1, int((cfg.get("vault") or {}).get("migration_ticks", 1)))


def system_lootable_min_star(cfg: dict) -> int:
    """可掠夺「系统/服务器」的最低容器星级（规则：3★/4★ 才载有系统）。"""
    return int((cfg.get("system") or {}).get("lootable_min_star", 3))


def system_upgrade_targets(cfg: dict) -> list[int]:
    """系统可升到的目标星级（默认 [3, 4]）。"""
    return [int(x) for x in (cfg.get("system") or {}).get("upgrade_target_stars", [3, 4])]


def stronghold_max(cfg: dict) -> int:
    """每队「升星据点」（3★/4★ 领地据点）上限，默认 2。"""
    return max(1, int((cfg.get("system") or {}).get("stronghold_max", 2)))


def system_required_for(cfg: dict, target_star: int) -> int:
    """升到 target_star 需要消耗几套系统：目标星级的系统一套。"""
    return 1 if target_star in system_upgrade_targets(cfg) else 0


def can_upgrade_with_system(cfg: dict, team: Team, point: Point, target_star: int | None = None) -> bool:
    """系统升星判定：2★ 基地 + 目标星级系统在手 → 可升成 3★/4★ 领地据点。

    与普通 upgrade_point（1★→2★，不耗系统）区分；target_star 缺省取「下一个可升星级」。
    """
    targets = system_upgrade_targets(cfg)
    if target_star is None:
        nxt = [t for t in targets if t > point.star]
        if not nxt:
            return False
        target_star = nxt[0]
    if target_star not in targets or target_star <= point.star:
        return False
    if point.star < 2:                      # 1★ 前哨不能直接装系统
        return False
    return team.systems.get(target_star, 0) >= 1


def protection(cfg: dict, star: int) -> dict:
    """容器防护分层：1 基础加固 → 4 零信任+审计。"""
    return cfg["container"]["protect"][str(star)]


def terrain(cfg: dict, name: str) -> dict:
    table = cfg["map"]["terrain"]
    return table.get(name) or table["plain"]


def terrain_def(cfg: dict, point: Point) -> float:
    """守方占据有利地形时的防御系数（仅对有主据点生效）。"""
    return float(terrain(cfg, point.terrain).get("def", 1.0))


def terrain_raid(cfg: dict, point: Point) -> float:
    """地形对袭扰效率的折减：林地/山地便于隐蔽与设伏。"""
    return float(terrain(cfg, point.terrain).get("raid", 1.0))


def terrain_output(cfg: dict, point: Point, res: str) -> float:
    """地形对据点产出的修正：山地多铁石、泽地多粮、林地偏弱。"""
    return float((terrain(cfg, point.terrain).get("output") or {}).get(res, 1.0))


def df_total(point: Point, cfg: dict) -> float:
    c = cfg["combat"]
    df = point.defense + point.fortify * c["fortify_per_level"] + point.garrison * c["garrison_per_unit"]
    if point.wall:
        df += c["wall_bonus"]
    if point.last_stand:
        df += c["last_stand_bonus"]
    if point.corrupting:
        df *= c["corrupting_mult"]
    if point.breached:
        df *= c["breached_mult"]
    if point.honeypots > 0:
        df *= c["honeypot_mult"]
    df *= protection(cfg, point.star)["df_mult"]
    # 地形只加成有主据点：中立废墟没有守军借势
    if point.owner is not None:
        df *= terrain_def(cfg, point)
    return max(df, 1.0)


def attack_power(cfg: dict, intel_level: int, multi_team: int, iron_spent: int = 8,
                 siege: bool = False) -> float:
    c = cfg["combat"]
    ai = c["base_attack"] + iron_spent * c["iron_per_attack"]
    ai += c["intel_bonus"].get(f"L{intel_level}", 0)
    if siege:
        ai += c["siege_engine_bonus"]
    if multi_team >= 2:
        ai += c["multi_team_bonus"]
    return ai


def breach_ai(cfg: dict, team: Team, points, point: Point, intel_level: int,
              multi_team: int, siege: bool = False) -> float:
    """攻坚 AI：跨河或跨敌关打有主据点时，承受指挥与补给惩罚。"""
    ai = attack_power(cfg, intel_level, multi_team, siege=siege)
    if point.owner is not None and point.owner != team.id:
        owned = [pid for pid, q in points.items() if q.owner == team.id]
        if needs_crossing(owned, point.id):
            ai -= float(cfg["map"]["river_cross_penalty"])
        if gate_penalty_applies(cfg, points, team, point.id):
            ai -= float(cfg["map"]["gate_penalty"])
    return max(ai, 1.0)


def enemy_gates(points, team_id: str) -> set[str]:
    """被敌方控制的关隘。中立关隘不封锁通行。"""
    return {g for g in GATE_IDS
            if points.get(g) is not None and points[g].owner not in (None, team_id)}


def gate_penalty_applies(cfg: dict, points, team: Team, target_id: str) -> bool:
    """最省的进攻路线要穿过敌控关隘时，跨关攻坚受罚。

    取「任一己方据点 → 目标」代价最低的一条路，若途经敌方关隘则判定成立；
    绕行路线代价更高，说明实战中确实被扼住了咽喉。
    """
    enemy = enemy_gates(points, team.id)
    if not enemy:
        return False
    if target_id in enemy:
        return True
    best = None
    for pid, q in points.items():
        if q.owner != team.id or pid == target_id:
            continue
        route = shortest_path(pid, target_id, cfg)
        if route["cost"] is None:
            continue
        if best is None or route["cost"] < best["cost"]:
            best = route
    return bool(best and set(path_through(best["path"])) & enemy)


def supply_plan(cfg: dict, points, team_id: str, a_id: str, b_id: str) -> dict:
    """补给线规划：优先绕开敌控关隘，绕不开则不可连；限制段数与路径代价。"""
    empty = {"ok": False, "path": [], "cost": None, "detour": False, "reason": "no_path"}
    if a_id == b_id:
        return {**empty, "reason": "same_point"}
    for pid in (a_id, b_id):
        q = points.get(pid)
        if not q or q.owner != team_id:
            return {**empty, "reason": "not_owned"}
    enemy = enemy_gates(points, team_id)
    base = shortest_path(a_id, b_id, cfg)
    if base["cost"] is None:
        return empty
    plan, detour = base, False
    if set(path_through(base["path"])) & enemy:
        alt = shortest_path(a_id, b_id, cfg, avoid=enemy)
        if alt["cost"] is None:
            return {**base, "ok": False, "detour": False, "reason": "gate_blocked"}
        plan, detour = alt, True
    path = plan["path"]
    if len(path) - 1 > int(cfg["map"]["supply_route_max_len"]):
        return {**plan, "ok": False, "detour": detour, "reason": "too_long"}
    if plan["cost"] > float(cfg["map"]["supply_route_cost_max"]):
        return {**plan, "ok": False, "detour": detour, "reason": "too_costly"}
    for pid in path[1:-1]:
        q = points.get(pid)
        if q is not None and q.owner not in (None, team_id):
            return {**plan, "ok": False, "detour": detour, "reason": "enemy_territory"}
    return {"ok": True, "path": path, "cost": plan["cost"], "detour": detour, "reason": "OK"}


def success_prob(ai: float, df: float, cfg: dict) -> float:
    c = cfg["combat"]
    p = c["success_base"] + (ai - df) / c["success_divisor"]
    return max(c["success_min"], min(c["success_max"], p))


def layer_success_prob(ai: float, df_layer: float, cfg: dict, opened: int = 0) -> float:
    """攻坚层成功率：比野战更保守的下限，避免高防据点靠掷硬币硬闯。

    opened = 本会话已突破层数；每突破一层降低一档难度（破口已开，后续推进更容易），
    使 4★/5★ 在合理时辰数内可打下，而不是靠连续掷硬币。
    """
    c = cfg["combat"]
    discount = float(cfg["breach_session"].get("layer_progress_discount", 0.0))
    ai_eff = ai + max(0, opened) * discount * max(df_layer, 1.0)
    p = c["success_base"] + (ai_eff - df_layer) / c["success_divisor"]
    return max(float(c["breach_success_min"]), min(c["success_max"], p))


def capacity(ai: float, df: float, layers: int, cfg: dict) -> int:
    """单时辰推进额度 K：覆盖全部层数，瓶颈由时辰数与层成功率承担。"""
    k = int(ai * float(cfg["breach_session"]["capacity_coef"]) / max(df, 1.0))
    return max(1, min(k, layers))


def layer_count(point: Point, cfg: dict) -> int:
    return int(cfg["breach_session"]["layer_count"][str(point.star)])


def layer_df(point: Point, cfg: dict, layer_index: int) -> float:
    coefs = cfg["breach_session"]["layer_coef"]
    keys = ["L1", "L2", "L3"]
    coef = coefs[keys[min(layer_index, len(keys) - 1)]]
    return df_total(point, cfg) * coef


def intel_bonus_level(team: Team, point_id: str) -> int:
    """情报加成等级：优先用逐模块分析积累的覆盖度换算，回退旧版 intel 字段。

    覆盖度 cap 满格视为 L3（完全掌握），否则按覆盖度比例折算；两者取高。
    """
    legacy = int(team.intel.get(point_id, 0))
    return legacy


def effective_intel(team: Team, point: Point, cfg: dict) -> int:
    """攻坚可用情报等级：覆盖度（主流程）与旧版 intel 取高。"""
    cap = float(cfg["analysis"]["coverage_cap"])
    cover = float(point.cover.get(team.id, 0.0)) if point.cover else 0.0
    by_cover = int(3 * min(1.0, cover / cap)) if cap > 0 else 0
    return max(intel_bonus_level(team, point.id), by_cover)


# ---------------- 容器分析 / 阶段解锁 ----------------

def module_names(cfg: dict, star: int) -> list[str]:
    """容器防护模块清单：1★2 个，2★以上 3 个。"""
    return list(cfg["container"]["protect"][str(star)]["features"])


def analyzed_count(cfg: dict, point: Point, team_id: str) -> int:
    """已暴露的模块数：由覆盖度推导，覆盖度掉落会重新失察。"""
    n = len(point.modules)
    if not n:
        return 0
    cap = float(cfg["analysis"]["coverage_cap"])
    return min(n, int(coverage(cfg, point, team_id) * n / cap + 1e-6))


def coverage(cfg: dict, point: Point, team_id: str) -> float:
    return float(point.cover.get(team_id, 0.0))


def coverage_cap(cfg: dict) -> float:
    return float(cfg["analysis"]["coverage_cap"])


def coverage_ready(cfg: dict, point: Point, team_id: str, key: str) -> bool:
    """覆盖度门槛：key = raid/build/breach_coverage。"""
    return coverage(cfg, point, team_id) >= float(cfg["analysis"][key])


def is_mastered(point: Point, team_id: str) -> bool:
    return team_id in point.mastered


# ---------------- 隐蔽战线：驻留 / 认知 ----------------

def active_influence(point: Point, tick: int) -> list[str]:
    """仍在生效的认知影响发起方（按队号排序）。"""
    return sorted(tid for tid, inf in point.influence.items()
                  if tick < int(inf.get("until", 0)))


def hunt_chance(cfg: dict, trace: int) -> float:
    """威胁狩猎命中率：驻留外传越多，痕迹越重，越容易被挖出。"""
    c = cfg["covert"]
    return min(float(c["hunt_max"]),
               float(c["hunt_base"]) + float(c["hunt_per_trace"]) * int(trace))


def covert_ready(cfg: dict, point: Point, team_id: str, key: str) -> bool:
    """隐蔽战线的覆盖门槛（预置 / 认知）单独放在 covert 配置里。"""
    return coverage(cfg, point, team_id) >= float(cfg["covert"][key])


def can_analyze(cfg: dict, team: Team, point: Point) -> bool:
    """只能分析不高于当前分析等级的容器，且本队尚未掌握。"""
    if point.star > team.analysis_tier:
        return False
    return coverage(cfg, point, team.id) < coverage_cap(cfg) - 1e-6


def max_owned_star(team: Team, points) -> int:
    return max((p.star for p in points.values() if p.owner == team.id), default=0)


def stage(cfg: dict, team: Team, points) -> int:
    """发育阶段：0 无点/1★，1 已升到 2★，2 已升到 3★，3 已升到 4★。"""
    return max(0, max_owned_star(team, points) - 1)


def role_unlocked(cfg: dict, team: Team, points, role: str) -> bool:
    need = int(cfg["stage"]["roles"].get(role, 0))
    return stage(cfg, team, points) >= need


def breach_unlocked(cfg: dict, team: Team, points) -> bool:
    return stage(cfg, team, points) >= int(cfg["stage"]["breach_min_stage"])


def upgrade_cost(cfg: dict, star: int) -> dict:
    return dict(cfg["upgrade"]["cost"].get(str(star), {}))


def can_upgrade(cfg: dict, point: Point) -> bool:
    return point.star < int(cfg["upgrade"]["max_star"])
