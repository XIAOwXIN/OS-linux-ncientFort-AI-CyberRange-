"""战场状态与构建。地图布局、地形与路网统一由 engine.map 提供。"""
from __future__ import annotations

import math
import random
import threading
from dataclasses import dataclass, field

from .map import POINTS, SPAWN_POS, build_neighbors

COLORS = ["红", "深蓝", "墨绿", "橙", "紫", "青", "金黄", "棕", "粉", "灰",
          "深红", "藏青", "橄榄绿", "琥珀", "靛蓝"]

SPEC_KEY = {5: "capital_5star", 4: "castle_4star", 3: "castle_3star", 2: "resource_2star", 1: "resource_1star",
            0: "danger_zone"}


@dataclass
class Point:
    id: str
    name: str
    x: int
    y: int
    star: int
    res: str
    max_durability: int
    durability: int
    defense: int
    terrain: str = "plain"
    gate: bool = False
    militia: int = 0
    owner: str | None = None
    fortify: int = 0
    wall: bool = False
    garrison: int = 0
    honeypots: int = 0
    siege: str | None = None
    raid_tick: int = -1
    breached: bool = False
    corrupting: bool = False
    negative_ticks: int = 0
    maintained: bool = False
    stock: dict = field(default_factory=lambda: {"food": 0, "stone": 0, "iron": 0})
    neighbors: list[str] = field(default_factory=list)
    # 容器模块：防护组件，逐模块分析；覆盖度按队记录（真实情报不会 100% 掌握）
    modules: list[dict] = field(default_factory=list)
    cover: dict[str, float] = field(default_factory=dict)          # 队 → 覆盖度
    cover_tick: dict[str, int] = field(default_factory=dict)      # 队 → 最近一次分析时辰
    mastered: list[str] = field(default_factory=list)             # 首次掌握过的队伍
    # 预置驻留：攻击队 → {tick, trace, last}；认知影响：发起队 → {tick, until}
    implants: dict[str, dict] = field(default_factory=dict)
    influence: dict[str, dict] = field(default_factory=dict)
    hunt_tick: int = -1
    # 袭扰/破防来源：供「追踪」溯源，记录最近一次公开行动的队伍
    raid_by: str | None = None
    raid_by_tick: int = -1
    # 反侦察冷却、伏击与工事
    counter_tick: int = -1
    ambush: bool = False
    ambush_tick: int = -1
    watch: bool = False
    last_stand: bool = False
    supply: list[str] = field(default_factory=list)


@dataclass
class Agent:
    id: str
    role: str
    quota: float = 0.0
    used: float = 0.0
    starved: bool = False

    @property
    def remaining(self) -> float:
        return round(self.quota - self.used, 4)


@dataclass
class Team:
    id: str
    name: str
    color: str
    resources: dict
    agents: dict[str, Agent]
    pool: float = 0.0
    quota_lock: object = field(default_factory=threading.RLock, repr=False)
    intel: dict[str, int] = field(default_factory=dict)
    intel_files: int = 0
    intel_level: int = 0
    score: float = 0.0
    alive: bool = True
    negative_food_ticks: int = 0
    empty_ticks: int = 0
    lost_all_tick: int | None = None
    # 领地柜（服务器）宿主：仅 3★+ 容器可挂载；单宿主，可迁移
    host_point: str | None = None
    vault_migration: dict | None = None
    # 掠夺来的「系统/服务器」镜像库存：星级 → 数量；用于把 2★ 基地升星成 3★/4★
    systems: dict[int, int] = field(default_factory=dict)
    ever_owned: bool = False
    hold_ticks: dict[str, int] = field(default_factory=dict)
    # 分析体系：tier 决定可分析的最高星级；mastered_by_star 记录各星级首次掌握的容器数
    analysis_tier: int = 1
    mastered_by_star: dict[int, int] = field(default_factory=dict)
    map_revealed: bool = False
    pos: tuple[int, int] | None = None
    # 战报统计：失察（情报掉线）、破防、焚毁、被归因次数
    faded_count: int = 0
    breach_count: int = 0
    raze_count: int = 0
    attributed: int = 0
    # 隐蔽战线统计：累计预置、猎杀他人驻留、发起认知作战
    implanted: int = 0
    hunted: int = 0
    influenced: int = 0
    # 试探敌方蜜罐：队 → 该点已试探次数；以及已确认的诱饵点
    probed: dict[str, int] = field(default_factory=dict)
    trap_found: dict[str, bool] = field(default_factory=dict)
    msg_tick: int = -1


@dataclass
class MatchState:
    cfg: dict
    seed: int
    points: dict[str, Point]
    teams: dict[str, Team]
    rng: random.Random
    store: object
    tick: int = 0
    phase: str = "init"
    sessions: dict[str, dict] = field(default_factory=dict)
    messages: list[dict] = field(default_factory=list)
    _session_seq: int = 0
    # 赛季日预算：逐队逐日累计正分，超出部分不入账
    daily_gain: dict[str, float] = field(default_factory=dict)
    daily_day: dict[str, int] = field(default_factory=dict)
    daily_capped: set = field(default_factory=set)

    def owned(self, team_id: str) -> list[Point]:
        return [p for p in self.points.values() if p.owner == team_id]

    def day_index(self) -> int:
        """赛程日：每 ticks_per_day 个时辰为一日，30 时辰 = 3 日。"""
        per = int((self.cfg.get("season") or {}).get("ticks_per_day", 0) or 0)
        if per <= 0:
            return 0
        return (max(1, self.tick) - 1) // per

    def award(self, team: Team, delta: float, reason: str = "") -> float:
        """计分闸门：正分受当日预算约束，负分照扣且不占额度。"""
        season = self.cfg.get("season") or {}
        budget = float(season.get("daily_budget", 0) or 0)
        if delta <= 0 or budget <= 0 or not int(season.get("ticks_per_day", 0) or 0):
            team.score += delta
            return delta
        day = self.day_index()
        if self.daily_day.get(team.id) != day:
            self.daily_day[team.id] = day
            self.daily_gain[team.id] = 0.0
        used = self.daily_gain.get(team.id, 0.0)
        granted = min(float(delta), max(0.0, budget - used))
        team.score += granted
        self.daily_gain[team.id] = used + granted
        if granted < float(delta) - 1e-9 and (team.id, day) not in self.daily_capped:
            self.daily_capped.add((team.id, day))
            self.log("SCORE_CAPPED", {"team": team.id, "day": day, "budget": budget,
                                      "requested": round(float(delta), 2),
                                      "granted": round(granted, 2),
                                      "dropped": round(float(delta) - granted, 2),
                                      "reason": reason})
        return granted

    def log(self, type: str, payload: dict, team_id: str | None = None,
            agent_id: str | None = None) -> None:
        self.store.emit(self.tick, self.phase, type, payload, team_id=team_id,
                        agent_id=agent_id)

    def new_session_id(self) -> str:
        self._session_seq += 1
        return f"s{self._session_seq:04d}"


def build_state(cfg: dict, seed: int, n_teams: int, store) -> MatchState:
    rng = random.Random(seed)
    points: dict[str, Point] = {}
    guards = cfg["map"]["neutral_garrison"]
    for raw in POINTS:
        star = int(raw["star"])
        spec = cfg["point"][SPEC_KEY[star]]
        # 0★ 高危区自带防守诱饵（残破工事），占领后直接成为守方陷阱
        decoy = (spec.get("decoy") or {}) if star == 0 else {}
        stock: dict[str, int] = {}
        for key, amount in spec["produce"].items():
            slot = (raw["res"] or "food") if key == "any" else key
            stock[slot] = stock.get(slot, 0) + amount * 4
        points[raw["id"]] = Point(
            id=raw["id"], name=raw["name"], x=raw["x"], y=raw["y"],
            star=star, res=raw["res"], terrain=raw["terrain"],
            gate=bool(raw.get("gate")),
            militia=int(guards.get(str(star), 0)),
            honeypots=int(decoy.get("initial", 0)),
            max_durability=spec["durability"], durability=spec["durability"],
            defense=spec["defense"], stock=stock,
            modules=[{"idx": k, "key": f"M{k + 1}", "name": feat, "by": None}
                     for k, feat in enumerate(cfg["container"]["protect"][str(star)]["features"])],
        )

    # 固定路网：地形语义决定连线，不再用「最近 4 个邻居」自动生成交叉边
    for pid, nids in build_neighbors().items():
        if pid in points:
            points[pid].neighbors = list(nids)

    # 出生：不分配据点，只给每队一个分散落位坐标（投影到最近的可站立处）
    teams: dict[str, Team] = {}
    for i in range(n_teams):
        tid = f"t{i + 1:03d}"
        agents = {
            "scout": Agent(id=f"{tid}_scout", role="scout"),
            "builder": Agent(id=f"{tid}_builder", role="builder"),
            "striker": Agent(id=f"{tid}_striker", role="striker"),
        }
        teams[tid] = Team(
            id=tid, name=f"队伍{i + 1}", color=COLORS[i % len(COLORS)],
            resources=dict(cfg["resource"]["initial_per_team"]),
            agents=agents, intel={},
            analysis_tier=int(cfg["analysis"]["tier_min"]),
            pos=SPAWN_POS[i % len(SPAWN_POS)],
        )

    return MatchState(cfg=cfg, seed=seed, points=points, teams=teams, rng=rng, store=store)


def distance(p: Point, q: Point) -> float:
    return math.hypot(p.x - q.x, p.y - q.y)
