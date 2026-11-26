"""Tick 循环：协商 → 执行 → 结算，三种阶段写同一份事件流。"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import config, rules
from .actions import COST, _drop_supply, _vault_shock, maybe_mount_vault, perform
from .bots import Bot
from .events import EventStore
from .state import SPEC_KEY, MatchState, build_state

ROLE_ORDER = ["scout", "builder", "striker"]
# 仲裁同级时的角色序（§9.4：锐士 > 司工 > 斥候）
ARB_ROLE_ORDER = ["striker", "builder", "scout"]


def _reset_quota(st: MatchState) -> None:
    q = st.cfg["quota"]
    for team in st.teams.values():
        locked = 0
        for agent in team.agents.values():
            unlocked = rules.role_unlocked(st.cfg, team, st.points, agent.role)
            agent.quota = float(q["base_per_agent"]) if unlocked else 0.0
            agent.used = 0.0
            agent.starved = False
            if not unlocked:
                locked += 1
        team.pool = float(q["pool"]) + float(q["base_per_agent"]) * locked


def _negotiate(st: MatchState) -> None:
    st.phase = "negotiate"
    for tid in sorted(st.teams):
        team = st.teams[tid]
        intents = []
        for role in ROLE_ORDER:
            agent = team.agents[role]
            intent = Bot(team, agent).plan(st)
            if intent:
                intents.append((agent, intent))
                st.log("INTENT_SUBMITTED", {"agent": agent.id, "planned": [intent], "note": ""},
                       team_id=tid, agent_id=agent.id)
        # 冲突只记账，不阻塞（M1）
        seen: dict[str, str] = {}
        for agent, intent in intents:
            target = str(intent.get("target"))
            if target in seen:
                st.log("CONFLICT", {"agents": [seen[target], agent.id], "target": target,
                                    "winner": seen[target]}, team_id=tid)
            else:
                seen[target] = agent.id
        intents.sort(key=lambda x: (-x[1]["priority"], 0 if x[0].starved else 1,
                                    ARB_ROLE_ORDER.index(x[0].role), x[0].id))
        for agent, intent in intents:
            if agent.remaining + team.pool < 0.5:
                agent.starved = True
            else:
                agent.starved = False


def _execute(st: MatchState) -> None:
    """执行阶段：按协商阶段报出的优先级降序花配额。

    协商（_negotiate）只把意图排了序并标注 starved，并不冻结配额；
    若执行阶段仍按固定的 ROLE_ORDER（斥候→司工→锐士）贪心推进，
    斥候会把 2+pool 的配额在侦察/分析上花光，锐士的攻坚链
    （器械 1 + 破防 2 + 逐层 1）就断在 breach 之后，永远调不到 solve。
    这里按 plan() 的 priority 排序，与 ARB_ROLE_ORDER（§9.4 锐士>司工>斥候）一致。
    """
    st.phase = "execute"
    for tid in sorted(st.teams):
        team = st.teams[tid]
        if not team.alive:
            continue
        for role in _execute_order(st, team):
            agent = team.agents[role]
            bot = Bot(team, agent)
            for _ in range(8):
                if agent.remaining + team.pool < 0.5:
                    break
                action = bot.next_action(st)
                if not action:
                    break
                res = perform(st, team, agent, action[0], action[1])
                if not res["ok"]:
                    st.log("PRECOND_FAILED", {"agent": agent.id, "skill": action[0],
                                              "target": action[1], "code": res["code"]},
                           team_id=tid, agent_id=agent.id)
                    break


def _execute_order(st: MatchState, team: Team) -> list[str]:
    """按本拍 plan() 的优先级给三个角色排序，同级回退 ARB_ROLE_ORDER。"""
    prio: dict[str, int] = {}
    for role in ROLE_ORDER:
        intent = Bot(team, team.agents[role]).plan(st)
        prio[role] = int(intent["priority"]) if intent else 0
    return sorted(ROLE_ORDER,
                  key=lambda r: (-prio[r], ARB_ROLE_ORDER.index(r)))


def _decay_intel(st: MatchState) -> None:
    """情报时效：覆盖度逐时辰衰减，掉出模块阈值即为「失察」。

    常规衰减不写事件（只在「失察」时记一条），避免事件流被逐时辰刷屏；
    前端按同一组参数本地模拟衰减，仅用于展示。
    """
    cfg = st.cfg
    decay = float(cfg["analysis"]["decay_per_tick"])
    grace = int(cfg["analysis"]["decay_grace_ticks"])
    # 预置驻留 = 持续外传：有驻留的点位情报衰减减半
    implant_mult = float(cfg["covert"]["implant_decay_mult"])
    for p in st.points.values():
        faded: list[str] = []
        changed: dict[str, float] = {}
        for tid, val in sorted(p.cover.items()):
            team = st.teams.get(tid)
            if not team or not team.alive or val <= 0:
                continue
            if st.tick - p.cover_tick.get(tid, -999) <= grace:
                continue
            before = rules.analyzed_count(cfg, p, tid)
            step = decay * (implant_mult if tid in p.implants else 1.0)
            p.cover[tid] = max(0.0, round(val - step, 1))
            after = rules.analyzed_count(cfg, p, tid)
            changed[tid] = p.cover[tid]
            if after < before:
                faded.append(tid)
                team.faded_count += 1
        if faded:
            st.log("INTEL_DECAY", {"pointId": p.id, "cover": changed, "faded": faded})


def _settle(st: MatchState) -> None:
    st.phase = "settle"
    cfg = st.cfg
    _decay_intel(st)
    # 认知影响到期：过期即恢复常态，记一条消退
    for p in st.points.values():
        for tid in sorted(tid for tid, inf in p.influence.items()
                          if st.tick >= int(inf.get("until", 0))):
            del p.influence[tid]
            st.log("INFLUENCE_ENDED", {"pointId": p.id, "attacker": tid}, team_id=tid)
    for tid in sorted(st.teams):
        team = st.teams[tid]
        if not team.alive:
            continue
        owned = st.owned(tid)
        income = {"food": 0, "stone": 0, "iron": 0}
        upkeep = 0
        for p in owned:
            spec = cfg["point"][SPEC_KEY[p.star]]
            attackers = rules.active_influence(p, st.tick)
            mult = float(cfg["covert"]["output_mult"]) if attackers else 1.0
            for key, amount in spec["produce"].items():
                res = (p.res or "food") if key == "any" else key
                gain = int(round(amount * mult * rules.terrain_output(cfg, p, res)))
                team.resources[res] = team.resources.get(res, 0) + gain
                income[res] += gain
            if attackers:
                # 叙事压制期间无法「维持」，断粮时照常腐化
                p.maintained = False
                st.log("INFLUENCE_TICK", {"pointId": p.id, "owner": tid,
                                          "attackers": attackers, "mult": mult},
                       team_id=tid)
            upkeep += spec["maintain_food"]
            st.award(team, p.star * cfg["score"]["defend_hold"], f"defend {p.id}")
            team.hold_ticks[p.id] = team.hold_ticks.get(p.id, 0) + 1

        # 补给线：两座相邻本方据点之间的连线，每时辰额外产粮（每条只算一次）
        supply_food = int(cfg["tactics"]["supply_route_food"])
        linked: set[str] = set()
        for p in owned:
            for qid in p.supply:
                q = st.points.get(qid)
                if q and q.owner == tid and p.id not in linked and qid not in linked:
                    linked.add(p.id)
                    linked.add(qid)
                    team.resources["food"] = team.resources.get("food", 0) + supply_food
                    income["food"] += supply_food

        delta = {k: income[k] for k in income}
        if team.resources["food"] >= upkeep:
            team.resources["food"] -= upkeep
            team.negative_food_ticks = 0
            for p in owned:
                p.corrupting = False
        else:
            team.resources["food"] = 0
            team.negative_food_ticks += 1
            for p in owned:
                if p.maintained:
                    p.maintained = False
                    continue
                p.corrupting = True
                loss = int(p.max_durability * cfg["corrupt"]["durability_loss_per_tick"])
                p.durability = max(0, p.durability - loss)
                if p.durability <= 0:
                    _drop_supply(st, p)
                    p.owner = None
                    p.breached = False
                    p.corrupting = False
                    st.log("POINT_STATE_CHANGED", {"pointId": p.id, "from": tid, "to": None,
                                                   "cause": "corrupted"}, team_id=tid)
                    _vault_shock(st, team, p.id, "corrupted")
            if team.negative_food_ticks >= cfg["corrupt"]["abandon_after_ticks"]:
                lost = sorted(st.owned(tid), key=lambda p: (p.star, p.id))
                if lost:
                    p = lost[0]
                    _drop_supply(st, p)
                    p.owner = None
                    p.durability = 0
                    st.log("POINT_STATE_CHANGED", {"pointId": p.id, "from": tid, "to": None,
                                                   "cause": "starved"}, team_id=tid)
                    _vault_shock(st, team, p.id, "starved")
                team.negative_food_ticks = 0

        has_points = bool(st.owned(tid))
        # 宿主旁路失守：host_point 仍指向已易主容器 → 操作系统关机（覆盖直改 owner 的旁路路径）
        if team.alive and team.host_point:
            hp = st.points.get(team.host_point)
            if not hp or hp.owner != tid:
                _vault_shock(st, team, team.host_point, "lost")
        # 领地柜迁移：窗口内推进；端点失守由 _vault_shock 即时拦截，这里只处理到达
        mig = team.vault_migration
        if mig and team.alive:
            src = st.points.get(mig.get("from"))
            dst = st.points.get(mig.get("to"))
            ok_ends = bool(src and src.owner == tid) and bool(dst and dst.owner == tid)
            if not ok_ends:
                # 直接改 owner 的旁路场景兜底（_transfer 已即时拦截）
                _vault_shock(st, team, mig.get("from") if not (src and src.owner == tid)
                             else mig.get("to"), "intercepted")
            elif st.tick >= int(mig.get("end_tick", st.tick)):
                team.host_point = mig["to"]
                team.vault_migration = None
                st.log("VAULT_MIGRATED", {"team": tid, "to": dst.id, "star": dst.star},
                       team_id=tid)
        # 兜底挂载：本队持有合格容器但宿主缺失（覆盖测试直改 owner 等旁路路径）
        if team.alive and not team.host_point and not team.vault_migration:
            maybe_mount_vault(st, team)
        # 领地归零：记录 3.5 的计时起点 T0；重占则清零并留痕
        if not has_points:
            if team.lost_all_tick is None and team.ever_owned:
                team.lost_all_tick = st.tick
                st.log("TERRITORY_ALL_LOST",
                       {"team": tid, "lostAllTick": st.tick,
                        "graceTicks": rules.elimination_grace(cfg)}, team_id=tid)
        elif team.lost_all_tick is not None:
            st.log("TERRITORY_RECOVERED",
                   {"team": tid, "lostAllTick": team.lost_all_tick,
                    "recoveredTick": st.tick}, team_id=tid)
            team.lost_all_tick = None

        team.resources["food"] = max(0, team.resources["food"])
        if has_points:
            st.award(team, cfg["score"]["survive_per_tick"], "survive")
        st.log("RESOURCE_TICK", {"income": income, "upkeep": upkeep,
                                 "delta": delta, "pool": dict(team.resources),
                                 "day": st.day_index(),
                                 "dailyGain": round(st.daily_gain.get(tid, 0.0), 2),
                                 "budget": float((cfg.get("season") or {}).get("daily_budget", 0) or 0),
                                 "score": round(team.score, 2)}, team_id=tid)

        # 淘汰：建成第一个据点后才开始计数；连续 grace_ticks 个时辰无据点即出局
        if not has_points:
            if team.ever_owned or not rules.elimination_requires_owned(cfg):
                team.empty_ticks += 1
                grace = rules.elimination_grace(cfg)
                if team.empty_ticks >= grace:
                    team.alive = False
                    st.log("TEAM_ELIMINATED",
                           {"team": tid, "reason": "no_territory",
                            "emptyTicks": team.empty_ticks, "graceTicks": grace,
                            "lostAllTick": team.lost_all_tick}, team_id=tid)
        else:
            team.empty_ticks = 0
            team.ever_owned = True

    # 死守只保本时辰：结算完毕即解除
    for p in st.points.values():
        p.last_stand = False


def _reset_tick_state(st: MatchState) -> None:
    """Tick 级状态不跨时辰：器械加成失效；攻坚进度跨时辰延续（§3.8.4 修订）。

    普通据点与大城一致：清空本时辰推进额度，保留已完成层数
    只在 duration_min 超时后作废。
    """
    for sid in sorted(st.sessions):
        s = st.sessions[sid]
        s["capacityUsed"] = 0
        if s.get("capital"):
            st.log("CAPITAL_STAGE_PERSISTED", {"sessionId": sid, "stage": s["done"],
                                               "stages": s["layers"]}, team_id=s["team"])
        else:
            st.log("BREACH_PROGRESS_PERSISTED", {"sessionId": sid, "pointId": s["pointId"],
                                                 "layersCleared": s["done"],
                                                 "layers": s["layers"],
                                                 "capacityK": s["capacity"]}, team_id=s["team"])
    for p in st.points.values():
        p.siege = None


def _ranking(st: MatchState) -> list[dict]:
    """排名：总分优先，其次情报覆盖合计与掌握数（真实对抗看的是「看得清」）。"""
    rows = []
    for tid, team in st.teams.items():
        owned = st.owned(tid)
        coverage = round(sum(p.cover.get(tid, 0.0) for p in st.points.values()), 1)
        mastered = sum(1 for p in st.points.values() if tid in p.mastered)
        rows.append({"team_id": tid, "name": team.name, "color": team.color,
                     "score": round(team.score, 2), "points": len(owned),
                     "intelLevel": team.intel_level, "intelFiles": team.intel_files,
                     "stage": rules.stage(st.cfg, team, st.points),
                     "analysisTier": team.analysis_tier,
                     "maxStar": max((p.star for p in owned), default=0),
                     "coverage": coverage, "mastered": mastered,
                     "faded": team.faded_count, "breach": team.breach_count,
                     "raze": team.raze_count, "attributed": team.attributed,
                     "implanted": team.implanted, "hunted": team.hunted,
                     "influenced": team.influenced,
                     "alive": team.alive, "emptyTicks": team.empty_ticks,
                     "lostAllTick": team.lost_all_tick,
                     "hostPoint": team.host_point,
                     "vaultMigration": dict(team.vault_migration) if team.vault_migration else None,
                     "systems": {str(k): v for k, v in sorted(team.systems.items())}})
    rows.sort(key=lambda r: (-r["score"], -r["coverage"], -r["intelLevel"], r["team_id"]))
    return rows


def _victory(st: MatchState, hold: dict[str, int]) -> tuple[str, str] | None:
    """终局判定：独占中军大帐满 hold_ticks，或只剩一队存活。"""
    alive = sorted(tid for tid, t in st.teams.items() if t.alive)
    if len(alive) == 1:
        return alive[0], "last_team"
    capital = st.points.get("p00")
    owner = capital.owner if capital else None
    for tid in alive:
        hold[tid] = hold.get(tid, 0) + 1 if tid == owner else 0
    need = int(st.cfg["victory"]["hold_ticks"])
    if owner and hold.get(owner, 0) >= need:
        return owner, "capital"
    return None


def run_match(cfg: dict, seed: int, n_teams: int, ticks: int,
              out_dir: str | Path | None = None, pace_sec: float = 0.0) -> dict:
    out = Path(out_dir) if out_dir else None
    store = EventStore(out / "events.jsonl" if out else None)
    st = build_state(cfg, seed, n_teams, store)
    spawn = {tid: list(t.pos) if t.pos else None for tid, t in st.teams.items()}
    st.log("MATCH_STARTED", {"mode": cfg["match"]["mode"], "teams": sorted(st.teams),
                             "seed": seed, "config_hash": cfg["_hash"], "spawn": spawn,
                             "points": len(st.points), "unowned": True})

    hold: dict[str, int] = {}
    ended: tuple[str, str] | None = None
    for t in range(1, ticks + 1):
        st.tick = t
        st.log("TICK_STARTED", {"tick": t, "alive_teams": sum(1 for x in st.teams.values() if x.alive)})
        _reset_quota(st)
        _negotiate(st)
        _execute(st)
        _settle(st)
        _reset_tick_state(st)
        st.log("TICK_ENDED", {"tick": t, "alive_teams": sum(1 for x in st.teams.values() if x.alive)})
        ended = _victory(st, hold)
        if pace_sec:
            time.sleep(pace_sec)
        if ended:
            break

    st.phase = "end"
    ranking = _ranking(st)
    reason = ended[1] if ended else "max_ticks"
    champion = ended[0] if ended else (ranking[0]["team_id"] if ranking else None)
    st.log("MATCH_ENDED", {"ranking": ranking, "reason": reason, "ticks": st.tick,
                           "champion": champion})
    digest = store.digest()
    store.close()

    result = {"seed": seed, "teams": n_teams, "ticks": st.tick, "reason": reason,
              "champion": champion,
              "config_hash": cfg["_hash"], "digest": digest, "ranking": ranking}
    if out:
        (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def replay_digest(cfg: dict, seed: int, n_teams: int, ticks: int) -> str:
    return run_match(cfg, seed, n_teams, ticks, out_dir=None)["digest"]
