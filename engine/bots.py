"""规则 bot：零据点开局，斥候扫雾/拆模块/建 1★/升 2★，司工升 3★，锐士再攻坚。

引擎侧门禁才是唯一裁决；这里只做确定性决策，用来验证闭环。
"""
from __future__ import annotations

from . import rules
from .actions import COST, RES_COST, quota_available
from .state import MatchState, Team

# 一条完整攻坚链：器械 + 破防 + 至少一次逐层判定
CHAIN_COST = COST["siege_engine"] + COST["breach"] + COST["solve"]

# 隐蔽战线技能：单独节奏，不参与攻坚链的配额预留
COVERT_SKILLS = {"implant_resident", "exfiltrate", "threat_hunt",
                 "influence_ops", "counter_influence"}

# 战术支线：追踪/反侦察/试探/工事/通信，低优先级，不得抢占主链配额
AUX_SKILLS = {"trace_follow", "counter_recon", "probe", "ambush", "fortify_wall",
              "build_supply_route", "abandon", "watchtower", "reinforce",
              "last_stand", "team_msg"}


def _afford(team: Team, skill: str) -> bool:
    return all(team.resources.get(k, 0) >= v for k, v in RES_COST.get(skill, {}).items())


def _afford_upgrade(st: MatchState, team: Team, star: int) -> bool:
    cost = rules.upgrade_cost(st.cfg, star)
    return all(team.resources.get(k, 0) >= v for k, v in cost.items() if k != "quota")


def _rotate(cands: list[str], team: Team) -> list[str]:
    """按队伍编号轮转候选，避免所有 bot 挤在同一个容器上。"""
    if not cands:
        return cands
    try:
        offset = int(team.id.lstrip("t")) % len(cands)
    except ValueError:
        offset = 0
    return cands[offset:] + cands[:offset]


def _has_foothold(st: MatchState, team: Team) -> bool:
    """大城攻坚前置：至少控制一个相邻据点（内网立足点）。"""
    cap = st.points.get("p00")
    if cap is None:
        return False
    return any(q.owner == team.id and q.id in cap.neighbors for q in st.points.values())


def _dist(team: Team, point) -> float:
    if not team.pos:
        return 0.0
    return (team.pos[0] - point.x) ** 2 + (team.pos[1] - point.y) ** 2


class Bot:
    PRIORITY_CAP = {5: 5, 4: 5, 3: 4, 2: 3, 1: 2}

    def __init__(self, team: Team, agent):
        self.team = team
        self.agent = agent

    # --- 协商阶段：只报一个意图 ---
    def plan(self, st: MatchState) -> dict | None:
        action = self.next_action(st)
        if not action:
            return None
        skill, params = action
        pid = params.get("pointId")
        priority = 3
        if pid and pid in st.points:
            p = st.points[pid]
            priority = self.PRIORITY_CAP.get(p.star, 2)
            if p.owner == self.team.id and p.breached:
                priority = min(5, priority + 1)
            elif p.owner == self.team.id:
                priority = min(priority, 3)
        need = COST[skill] or 0.5
        if skill in ("upgrade_point",):
            priority = 5
        elif skill in ("siege_engine", "breach", "solve"):
            need = CHAIN_COST
            priority = 5
        elif skill == "vault":
            priority = 5
        elif skill in ("recon_area", "analyze_module") or skill in COVERT_SKILLS \
                or skill in AUX_SKILLS:
            # 侦察/分析/潜伏/战术支线不得抢占攻坚的公共池
            priority = min(priority, 3)
        # 攻坚已解锁：无论当前拍做什么，都先为整条攻坚链预留配额
        if (self.agent.role == "striker" and skill not in ("vault", "influence_ops")
                and skill not in AUX_SKILLS
                and rules.breach_unlocked(st.cfg, self.team, st.points)):
            need = max(need, CHAIN_COST)
            priority = 5
        # 锐士一旦有可打穿的容器，就为整条攻坚链预留配额
        if (self.agent.role == "striker"
                and skill not in ("vault", "raid_point", "influence_ops")
                and skill not in AUX_SKILLS):
            target = self._chain_target(st)
            if target:
                need = max(need, CHAIN_COST)
                priority = 5
        return {"skill": skill, "target": pid or params.get("sessionId"),
                "quota_need": need, "priority": priority}

    def _feasible(self, st: MatchState, pid: str) -> bool:
        """可达性：单时辰额度 K>=1 且剩余时辰足够走完层数。

        进度跨时辰延续后，不再要求一次会话打穿。
        """
        p = st.points[pid]
        if pid == "p00":
            return (rules.coverage(st.cfg, p, self.team.id) >= rules.coverage_cap(st.cfg)
                    and any(q.owner == self.team.id and q.id in p.neighbors
                            for q in st.points.values()))
        ai = rules.breach_ai(st.cfg, self.team, st.points, p,
                             rules.effective_intel(self.team, p, st.cfg), 1, siege=True)
        df = rules.df_total(p, st.cfg)
        layers = rules.layer_count(p, st.cfg)
        k = rules.capacity(ai, df, layers, st.cfg)
        if k < 1:
            return False
        remain = max(1, int(st.cfg["match"].get("ticks", 20)) - st.tick + 1)
        return -(-layers // k) <= remain

    def _chain_target(self, st: MatchState) -> str | None:
        """可打穿的容器：缺系统时优先 3★+（能掠夺系统），否则按星级从低到高。

        5★ 大城走独立的 _capital_target（需全量情报 + 立足点），不在此处轮转。
        """
        if not rules.breach_unlocked(st.cfg, self.team, st.points):
            return None
        cands = [pid for pid, p in st.points.items()
                 if pid != "p00"
                 and p.owner != self.team.id and p.star in (2, 3, 4, 5)
                 and not any(s["team"] == self.team.id and s["pointId"] == pid
                             for s in st.sessions.values())
                 and rules.coverage_ready(st.cfg, p, self.team.id, "breach_coverage")
                 and self._feasible(st, pid)
                 and self.team.resources.get("iron", 0) >= (
                     RES_COST["breach"].get("iron", 0)
                     if p.siege == self.team.id else
                     RES_COST["siege_engine"].get("iron", 0) + RES_COST["breach"].get("iron", 0))]
        if not cands:
            return None
        # 缺系统镜像 → 优先 3★+ 容器（唯一系统来源）
        need_system = any(st.points[pid].star >= rules.system_lootable_min_star(st.cfg)
                          for pid in cands) and not any(
            self.team.systems.get(t, 0) > 0 for t in rules.system_upgrade_targets(st.cfg))
        if need_system:
            hi = [pid for pid in cands
                  if st.points[pid].star >= rules.system_lootable_min_star(st.cfg)]
            if hi:
                cands = hi
        cands.sort(key=lambda pid: (st.points[pid].star, pid))
        best_star = st.points[cands[0]].star
        group = [pid for pid in cands if st.points[pid].star == best_star]
        return _rotate(group, self.team)[0]

    def next_action(self, st: MatchState) -> tuple[str, dict] | None:
        if not rules.role_unlocked(st.cfg, self.team, st.points, self.agent.role):
            return None
        if self.agent.role == "scout":
            return self._scout(st)
        if self.agent.role == "builder":
            return self._builder(st)
        return self._striker(st)

    # ---------------- 斥候：扫雾 → 拆模块 → 建 1★ → 升 2★ ----------------
    def _scout(self, st: MatchState) -> tuple[str, dict] | None:
        team = self.team
        if not team.map_revealed:
            return ("recon_area", {})

        mine = sorted(st.owned(team.id), key=lambda p: p.id)
        cap = int(st.cfg["container"]["max_owned_per_team"])

        # 1) 手上 1★ 能升就升，尽早解锁司工
        for p in mine:
            if p.star == 1 and rules.can_upgrade(st.cfg, p) and _afford_upgrade(st, team, p.star):
                return ("upgrade_point", {"pointId": p.id})

        # 2) 覆盖度达标的 1★ 空地 → 建前哨（先石后粮，保证升星有石）
        if len(mine) < cap:
            sites = [p for p in st.points.values()
                     if p.owner is None and p.star == 1 and p.durability > 0
                     and p.militia <= 0
                     and rules.coverage_ready(st.cfg, p, team.id, "build_coverage")]
            if sites:
                sites.sort(key=lambda p: (p.res != "stone", _dist(team, p), p.id))
                return ("build_outpost", {"pointId": sites[0].id})

        # 3) 隐蔽战线：外传 / 预置 / 威胁狩猎，按节奏穿插
        covert = self._covert(st)
        if covert:
            return covert

        # 4) 战术支线：溯源 / 反侦察 / 试探（按节奏穿插，不独占配额）
        tactic = self._search_tactics(st, mine)
        if tactic:
            return tactic
        msg = self._msg(st)
        if msg:
            return msg

        # 5) 持续分析：优先把「可掠夺系统的 3★+ 容器」补到攻坚门槛，再泛化分析
        cands = [p for p in st.points.values() if rules.can_analyze(st.cfg, team, p)]
        if cands:
            need_system = not any(team.systems.get(t, 0) > 0
                                  for t in rules.system_upgrade_targets(st.cfg))

            def _prio(p):
                # 大城情报就绪阶段：tier 已能分析 5★ 时，集中补齐 p00 覆盖度
                if (p.id == "p00" and team.analysis_tier >= p.star
                        and rules.coverage(st.cfg, p, team.id) < rules.coverage_cap(st.cfg)
                        and _has_foothold(st, team)):
                    return (-1, 0, 0, 0, p.id)
                # 缺系统时：3★+ 且接近攻坚门槛的容器最优先（集中火力打穿一个）
                if need_system and p.star >= rules.system_lootable_min_star(st.cfg):
                    return (0, -rules.coverage(st.cfg, p, team.id), p.star, p.id)
                return (1, 0 if p.star == team.analysis_tier else 1,
                        0 if not rules.is_mastered(p, team.id) else 1,
                        -rules.coverage(st.cfg, p, team.id), p.id)

            cands.sort(key=_prio)
            return ("analyze_module", {"pointId": cands[0].id})

        # 6) 兜底：旧版情报侦察（敌方据点）
        spy = [pid for pid, p in st.points.items()
               if p.owner not in (None, team.id) and team.intel.get(pid, 0) < 1]
        if spy:
            spy.sort(key=lambda pid: (st.points[pid].star, pid))
            return ("recon_scan", {"pointId": spy[0]})
        return None

    def _covert(self, st: MatchState) -> tuple[str, dict] | None:
        """长期潜伏的节奏：偶发外传 > 铺驻留 > 主动狩猎，不挤占逐时辰分析。"""
        team = self.team
        # 先外传：已经有驻留的敌国据点，按节奏取走情报
        if st.tick % 2 == 0:
            for pid in sorted(p.id for p in st.points.values() if team.id in p.implants):
                p = st.points[pid]
                if p.owner in (None, team.id):
                    continue
                if p.implants[team.id].get("last") != st.tick:
                    return ("exfiltrate", {"pointId": pid})
        # 再预置：每 3 个时辰铺一个，优先高星敌国据点
        if st.tick % 3 == 0:
            cands = [p for p in st.points.values()
                     if p.owner not in (None, team.id) and team.id not in p.implants
                     and rules.covert_ready(st.cfg, p, team.id, "implant_coverage")]
            if cands:
                cands.sort(key=lambda p: (-p.star, p.id))
                return ("implant_resident",
                        {"pointId": _rotate([p.id for p in cands], team)[0]})
        # 威胁狩猎：每 5 个时辰搜一次本方 2★ 以上据点
        if st.tick % 5 == 0:
            mine = [p for p in st.owned(team.id) if p.star >= 2 and p.hunt_tick != st.tick]
            if mine:
                mine.sort(key=lambda p: (-p.star, p.id))
                return ("threat_hunt", {"pointId": mine[0].id})
        return None

    # ---------------- 战术支线：溯源 / 反侦察 / 试探 / 通讯 ----------------
    def _msg(self, st: MatchState) -> tuple[str, dict] | None:
        """队内通讯：每 6 个时辰一条，保证叙事里有人声。"""
        team = self.team
        if st.tick % 6 != 0 or team.msg_tick == st.tick:
            return None
        texts = {
            "scout": f"侦察简报：析Lv{team.analysis_tier}，已掌握 "
                     f"{sum(1 for p in st.points.values() if team.id in p.mastered)} 个容器",
            "builder": f"工事简报：据点 {len(st.owned(team.id))} 座，存粮 "
                       f"{int(team.resources.get('food', 0))}",
            "striker": f"前线简报：破防 {team.breach_count} 次，焚毁 {team.raze_count} 座",
        }
        return ("team_msg", {"text": texts.get(self.agent.role, "保持队形")})

    def _search_tactics(self, st: MatchState, mine) -> tuple[str, dict] | None:
        """斥候支线：溯源优先，反侦察与试探按节奏穿插，避免刷空配额。"""
        team = self.team
        for p in sorted(mine, key=lambda p: p.id):
            if p.raid_by and p.raid_by != team.id:
                return ("trace_follow", {"pointId": p.id})
        cooldown = int(st.cfg["tactics"]["counter_recon_cooldown"])
        if st.tick % 3 == 0:
            for p in sorted(mine, key=lambda p: p.id):
                enemy = any(tid != team.id and v > 0 for tid, v in p.cover.items())
                if enemy and st.tick - p.counter_tick >= cooldown:
                    return ("counter_recon", {"pointId": p.id})
        if st.tick % 4 == 2:
            cands = [p for p in st.points.values()
                     if p.owner not in (None, team.id) and not team.trap_found.get(p.id)]
            if cands:
                cands.sort(key=lambda p: (-p.star, p.id))
                return ("probe", {"pointId": _rotate([p.id for p in cands], team)[0]})
        return None

    def _fortify_tactics(self, st: MatchState, mine) -> tuple[str, dict] | None:
        """司工支线：城墙 → 望楼 → 补给线 → 增援。"""
        team = self.team
        for p in sorted(mine, key=lambda p: (-p.star, p.id)):
            if not p.wall and _afford(team, "fortify_wall"):
                return ("fortify_wall", {"pointId": p.id})
        for p in sorted(mine, key=lambda p: (-p.star, p.id)):
            if not p.watch and _afford(team, "watchtower"):
                return ("watchtower", {"pointId": p.id})
        limit = int(st.cfg["map"]["supply_route_max_len"])
        if _afford(team, "build_supply_route"):
            # 非相邻据点也可连线：走最短路径，绕开敌控关隘
            own = sorted(mine, key=lambda p: p.id)
            for i, p in enumerate(own):
                if len(p.supply) >= limit:
                    continue
                for q in own[i + 1:]:
                    if q.id in p.supply or len(q.supply) >= limit:
                        continue
                    if rules.supply_plan(st.cfg, st.points, team.id, p.id, q.id)["ok"]:
                        return ("build_supply_route", {"pointId": p.id, "toId": q.id})
        units = int(st.cfg["tactics"]["reinforce_units"])
        cap = int(st.cfg["tactics"]["reinforce_max_garrison"])
        for p in sorted(mine, key=lambda p: (-p.star, p.id)):
            if p.raid_by_tick >= 0 and p.garrison + units <= cap and _afford(team, "reinforce"):
                return ("reinforce", {"pointId": p.id})
        return None

    def _striker_tactics(self, st: MatchState) -> tuple[str, dict] | None:
        """锐士支线：死守 → 伏击 → 增援，只在没有可打目标时兜底。"""
        team = self.team
        mine = st.owned(team.id)
        for p in sorted(mine, key=lambda p: (p.durability / max(1, p.max_durability), p.id)):
            if p.durability < p.max_durability * 0.4 and not p.last_stand \
                    and _afford(team, "last_stand"):
                return ("last_stand", {"pointId": p.id})
        for p in sorted(mine, key=lambda p: (-p.star, p.id)):
            if not p.ambush and p.raid_by_tick >= 0 and st.tick - p.raid_by_tick <= 3:
                return ("ambush", {"pointId": p.id})
        units = int(st.cfg["tactics"]["reinforce_units"])
        cap = int(st.cfg["tactics"]["reinforce_max_garrison"])
        for p in sorted(mine, key=lambda p: (-p.star, p.id)):
            if st.tick % 5 == 0 and p.raid_by_tick >= 0 \
                    and p.garrison + units <= cap and _afford(team, "reinforce"):
                return ("reinforce", {"pointId": p.id})
        return None

    # ---------------- 司工：升 3★ → 修复/加固 → 建 2★ ----------------
    def _builder(self, st: MatchState) -> tuple[str, dict] | None:
        team = self.team
        mine = sorted(st.owned(team.id), key=lambda p: p.id)

        # 1) 攒到系统就升星：2★+3★系统 → 3★；3★+4★系统 → 4★（受据点上限约束）
        upgradable = [p for p in mine if p.star >= 2 and rules.can_upgrade(st.cfg, p)]
        for p in upgradable:
            for t in rules.system_upgrade_targets(st.cfg):
                if t <= p.star:
                    continue
                if (rules.can_upgrade_with_system(st.cfg, team, p, t)
                        and _afford_upgrade(st, team, p.star)
                        and len([q for q in st.owned(team.id) if q.star >= 3])
                        < rules.stronghold_max(st.cfg)):
                    return ("upgrade_point", {"pointId": p.id, "targetStar": t})
        # 2) 反制舆情：本方据点被认知压制时优先处理
        for p in mine:
            if rules.active_influence(p, st.tick):
                return ("counter_influence", {"pointId": p.id})
        # 3) 被破防优先修复
        for p in mine:
            if p.breached and _afford(team, "repair"):
                return ("repair", {"pointId": p.id})
        # 4) 残血修复
        for p in mine:
            if p.durability < p.max_durability * 0.6 and _afford(team, "repair"):
                return ("repair", {"pointId": p.id})
        # 5) 加固
        for p in mine:
            if p.fortify < 3 and _afford(team, "fortify"):
                return ("fortify", {"pointId": p.id})
        # 6) 建前哨：只建已分析的 2★（1★ 交给斥候起步）
        cap = int(st.cfg["container"]["max_owned_per_team"])
        if len(mine) < cap and _afford(team, "build_outpost"):
            sites = [p for p in st.points.values()
                     if p.owner is None and p.star <= 2 and p.durability > 0
                     and p.militia <= 0
                     and rules.coverage_ready(st.cfg, p, team.id, "build_coverage")]
            if sites:
                sites.sort(key=lambda p: (-p.star, _dist(team, p), p.id))
                return ("build_outpost", {"pointId": sites[0].id})
        # 7) 蜜罐（消耗铁，铁少于 10 时留给攻坚）
        if team.resources.get("iron", 0) > 10:
            for p in mine:
                if (p.honeypots < st.cfg["honeypot"]["max_per_point"]
                        and _afford(team, "deploy_honeypot")):
                    return ("deploy_honeypot", {"pointId": p.id})
        # 8) 工事支线：城墙 / 望楼 / 补给线 / 增援
        tactic = self._fortify_tactics(st, mine)
        if tactic:
            return tactic
        return self._msg(st)

    # ---------------- 锐士：3★ 前袭扰，3★ 后攻坚 ----------------
    def _capital_target(self, st: MatchState) -> tuple[str, dict] | None:
        """5★ 中军大帐：打通前置条件后组织攻坚，攻下靠 hold_ticks 直接终结对局。"""
        team = self.team
        p = st.points.get("p00")
        if p is None or p.owner == team.id:
            return None
        # 已有进行中的大城会话时，继续 solve 而不重复发起 breach
        if any(s["team"] == team.id and s["pointId"] == "p00" for s in st.sessions.values()):
            return None
        if rules.coverage(st.cfg, p, team.id) < rules.coverage_cap(st.cfg):
            return None
        if not any(q.owner == team.id and q.id in p.neighbors for q in st.points.values()):
            return None
        if not self._feasible(st, "p00"):
            return None
        if p.siege != team.id:
            if quota_available(team, self.agent, CHAIN_COST) and _afford(team, "siege_engine"):
                return ("siege_engine", {"pointId": "p00"})
            return None
        if quota_available(team, self.agent, COST["breach"]) and _afford(team, "breach"):
            return ("breach", {"pointId": "p00"})
        return None

    def _influence(self, st: MatchState) -> tuple[str, dict] | None:
        """认知作战：每 3 个时辰压一个已看清、尚未被压制的敌国据点。"""
        if st.tick % 3 != 1:
            return None
        team = self.team
        cands = [p.id for p in st.points.values()
                 if p.owner not in (None, team.id)
                 and rules.covert_ready(st.cfg, p, team.id, "influence_coverage")
                 and not rules.active_influence(p, st.tick)]
        if not cands:
            return None
        cands.sort(key=lambda pid: (-st.points[pid].star, pid))
        return ("influence_ops", {"pointId": _rotate(cands, team)[0]})

    def _clear_guard(self, st: MatchState) -> tuple[str, dict] | None:
        """清剿中立守军：2★ 以上空地需先归零 militia，司工才能建点。"""
        cands = [p for p in st.points.values()
                 if p.owner is None and p.militia > 0 and p.raid_tick != st.tick
                 and rules.coverage_ready(st.cfg, p, self.team.id, "raid_coverage")]
        if not cands:
            return None
        cands.sort(key=lambda p: (-p.star, _dist(self.team, p), p.id))
        return ("raid_point", {"pointId": cands[0].id})

    def _striker(self, st: MatchState) -> tuple[str, dict] | None:
        team = self.team
        # 可处置目标：敌方据点（含中立容器——系统掠夺的主要来源）
        spy = [pid for pid, p in st.points.items()
               if p.owner != team.id
               and rules.coverage_ready(st.cfg, p, team.id, "raid_coverage")]

        # 攻坚未解锁：先认知施压，再袭扰
        if not rules.breach_unlocked(st.cfg, team, st.points):
            infl = self._influence(st)
            if infl:
                return infl
            targets = [pid for pid in spy if st.points[pid].raid_tick != st.tick]
            if targets:
                targets.sort(key=lambda pid: (-st.points[pid].star, pid))
                return ("raid_point", {"pointId": _rotate(targets, team)[0]})
            tactic = self._striker_tactics(st)
            if tactic:
                return tactic
            guard = self._clear_guard(st)
            if guard:
                return guard
            return self._msg(st)

        # 1) 已有会话继续打（未超时、未触容量上限）
        for sid in sorted(st.sessions):
            s = st.sessions[sid]
            if (s["team"] == team.id
                    and s["done"] < s["layers"]
                    and s.get("capacityUsed", 0) < s["capacity"]
                    and s["elapsed"] < s["limit"]):
                return ("solve", {"sessionId": sid})

        # 2) 已破防 → 缺系统则掠夺系统（3★+ 容器），缺铁则抢铁，否则窃取情报
        breached = [pid for pid in spy if st.points[pid].breached]
        if breached and quota_available(team, self.agent, COST["vault"]):
            if "p00" in breached:
                return ("vault", {"pointId": "p00", "mode": "seize"})
            iron = team.resources.get("iron", 0)
            if iron < 6:
                iron_loot = [pid for pid in breached if st.points[pid].stock.get("iron", 0) > 0]
                if iron_loot:
                    iron_loot.sort(key=lambda pid: (-st.points[pid].stock.get("iron", 0), pid))
                    return ("vault", {"pointId": iron_loot[0], "mode": "loot"})
            system_loot = [pid for pid in breached
                           if st.points[pid].star >= rules.system_lootable_min_star(st.cfg)
                           and st.points[pid].breached]
            if system_loot:
                system_loot.sort(key=lambda pid: (-st.points[pid].star, pid))
                return ("vault", {"pointId": system_loot[0], "mode": "loot"})
            breached.sort(key=lambda pid: (-st.points[pid].star, pid))
            return ("vault", {"pointId": breached[0], "mode": "extract"})

        # 2.5) 大城攻坚：全量情报 + 相邻立足点 + 器械齐备即优先推进
        cap = self._capital_target(st)
        if cap:
            return cap

        # 3) 2/3 星容器：架器械 → 破防 → 逐层
        target = self._chain_target(st)
        if target:
            p = st.points[target]
            chain_need = CHAIN_COST - (COST["siege_engine"] if p.siege == team.id else 0)
            if p.siege != team.id and quota_available(team, self.agent, CHAIN_COST):
                return ("siege_engine", {"pointId": target})
            if quota_available(team, self.agent, chain_need) and _afford(team, "breach"):
                return ("breach", {"pointId": target})

        # 5) 认知作战：攻坚之余压住对方产出
        infl = self._influence(st)
        if infl:
            return infl

        # 5.5) 战术：死守 / 伏击 / 增援（主链无活可干时兜底）
        tactic = self._striker_tactics(st)
        if tactic:
            return tactic

        # 6) 袭扰：只打敌方据点，且同一时辰同一点只能一次
        targets = [pid for pid in spy if st.points[pid].owner is not None
                   and st.points[pid].raid_tick != st.tick]
        if targets:
            targets.sort(key=lambda pid: (-st.points[pid].star, pid))
            return ("raid_point", {"pointId": _rotate(targets, team)[0]})

        guard = self._clear_guard(st)
        if guard:
            return guard
        return self._msg(st)
