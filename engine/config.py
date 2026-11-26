"""配置加载：§七 参数总表是唯一常量源。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = ROOT / "config.json"


def load(path: str | Path | None = None) -> dict:
    p = Path(path) if path else DEFAULT_PATH
    raw = p.read_bytes()
    cfg = json.loads(raw.decode("utf-8"))
    cfg["_hash"] = hashlib.sha256(raw).hexdigest()[:16]
    validate(cfg)
    return cfg


def validate(cfg: dict) -> None:
    """启动即校验关键参数，避免部署时带着残缺配置跑出一局怪结果。"""
    errors: list[str] = []

    def get(path: str):
        cur = cfg
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None, False
            cur = cur[part]
        return cur, True

    checks = (
        ("tick.duration_min", int), ("tick.max_tick_6team", int),
        ("match.teams", int), ("match.max_teams", int), ("match.agents_per_team", int),
        ("quota.base_per_agent", (int, float)), ("quota.pool", (int, float)),
        ("resource.initial_per_team.food", int), ("resource.abandon_recover", (int, float)),
        ("point.capital_5star.durability", int), ("point.castle_4star.durability", int), ("point.castle_3star.defense", int),
        ("combat.base_attack", (int, float)), ("combat.last_stand_bonus", (int, float)),
        ("honeypot.fake_intel_rate", (int, float)), ("honeypot.detect_max", (int, float)),
        ("score.capture_5star", (int, float)), ("score.capture_4star", (int, float)), ("score.trace", (int, float)),
        ("score.capture_0star", (int, float)), ("point.danger_zone.durability", int),
        ("point.danger_zone.decoy.initial", int), ("point.danger_zone.decoy.max", int),
        ("point.danger_zone.decoy.raid_trigger", (int, float)),
        ("point.danger_zone.decoy.fake_intel_rate", (int, float)),
        ("point.danger_zone.decoy.quota_loss", (int, float)),
        ("point.danger_zone.decoy.penalty", (int, float)),
        ("point.danger_zone.decoy.bonus", (int, float)),
        ("analysis.coverage_cap", (int, float)), ("analysis.decay_per_tick", (int, float)),
        ("covert.hunt_max", (int, float)), ("victory.hold_ticks", int),
        ("tactics.counter_recon_cut", (int, float)), ("tactics.supply_route_food", int),
        ("map.supply_route_max_len", int), ("collab.msg_max_chars", int),
        ("map.supply_route_cost_max", (int, float)), ("map.gate_penalty", (int, float)),
        ("map.neutral_garrison.2", int), ("map.terrain.plain.move", (int, float)),
        ("map.terrain.plain.def", (int, float)), ("map.river_cross_penalty", (int, float)),
        ("map.terrain.pass.move", (int, float)), ("map.terrain.pass.def", (int, float)),
        ("map.terrain.pass.raid", (int, float)),
        ("season.matches", int), ("season.ticks_per_day", int),
        ("season.daily_budget", (int, float)), ("season.elo_start", (int, float)),
        ("season.elo_k", (int, float)), ("season.elo_factor_span", (int, float)),
        ("season.elo_factor_floor", (int, float)), ("season.elo_factor_ceil", (int, float)),
        ("season.penalty.base", (int, float)),
        ("season.penalty.rates.honeypot", (int, float)),
        ("season.penalty.rates.scan", (int, float)),
        ("season.penalty.rates.invalid", (int, float)),
        ("season.penalty.rates.multi_account", (int, float)),
        ("season.penalty.cap_per_hit", (int, float)),
        ("season.penalty.daily_limit_per_type", int),
    )
    for path, typ in checks:
        value, ok = get(path)
        if not ok:
            errors.append(f"缺少配置 {path}")
        elif not isinstance(value, typ) or isinstance(value, bool):
            errors.append(f"配置 {path} 类型应为 {typ}")

    if errors:
        raise ValueError("配置校验失败：\n - " + "\n - ".join(errors))

    if not 1 <= int(cfg["match"]["agents_per_team"]) <= 3:
        raise ValueError("配置 match.agents_per_team 必须在 1 到 3 之间")

    if int(cfg["victory"]["hold_ticks"]) < 1:
        errors.append("victory.hold_ticks 至少为 1")
    if not 2 <= int(cfg["match"]["teams"]) <= int(cfg["match"]["max_teams"]) <= 15:
        errors.append("match.teams 必须在 2..max_teams(<=15) 之间")
    if float(cfg["combat"]["success_min"]) > float(cfg["combat"]["success_max"]):
        errors.append("combat.success_min 不得高于 success_max")
    breach_min = float(cfg["combat"].get("breach_success_min", cfg["combat"]["success_min"]))
    if not float(cfg["combat"]["success_min"]) <= breach_min <= float(cfg["combat"]["success_max"]):
        errors.append("combat.breach_success_min 必须在 success_min 与 success_max 之间")
    if int(cfg["breach_session"].get("capacity_coef", 3)) < 1:
        errors.append("breach_session.capacity_coef 至少为 1")
    if float(cfg["analysis"]["coverage_cap"]) <= 0:
        errors.append("analysis.coverage_cap 必须为正")
    if int(cfg["analysis"]["tier_max"]) < 5:
        errors.append("analysis.tier_max 必须覆盖唯一 5★ 大城")
    if int(cfg["map"]["points"].get("5", 0)) != 1:
        errors.append("map.points.5 必须为 1")
    stages = cfg["breach_session"].get("capital_stages")
    if (not isinstance(stages, list) or len(stages) < 6
            or len(stages) != cfg["breach_session"]["layer_count"].get("5")
            or any(not isinstance(stage, str) or not stage.strip() for stage in stages)):
        errors.append("capital_stages 必须包含至少六个非空阶段，且与五星层数一致")
    if int(cfg["upgrade"]["max_star"]) > 4 or any(
            int(star) > 4 for star in cfg.get("system", {}).get("upgrade_target_stars", [])):
        errors.append("普通升星不可生成五星据点")
    if not isinstance(cfg["season"]["tiers"], list) or not cfg["season"]["tiers"]:
        errors.append("season.tiers 必须为非空数组")
    if float(cfg["season"]["elo_factor_floor"]) > float(cfg["season"]["elo_factor_ceil"]):
        errors.append("season.elo_factor_floor 不得高于 elo_factor_ceil")
    if int(cfg["season"]["ticks_per_day"]) < 1:
        errors.append("season.ticks_per_day 至少为 1")
    for star in ("0", "1", "2", "3", "4", "5"):
        node, ok = get(f"container.protect.{star}.df_mult")
        if not ok or float(node) <= 0:
            errors.append(f"container.protect.{star}.df_mult 必须为正")
        layers, ok = get(f"breach_session.layer_count.{star}")
        if not ok or int(layers) < 1:
            errors.append(f"breach_session.layer_count.{star} 至少为 1")
        features, ok = get(f"container.protect.{star}.features")
        if not ok or not isinstance(features, list) or not features:
            errors.append(f"container.protect.{star}.features 必须为非空数组")
    if errors:
        raise ValueError("配置校验失败：\n - " + "\n - ".join(errors))
