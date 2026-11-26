"""地图模块：固定地理布局、地形语义与带权路网。

设计依据（贴合原始《古战场海岛地图点位配置》）：
- 30 个据点：4 星主城堡 5 座（中军大帐、大将军营、地道要塞、渡江码头、水寨村）、
  3 星次级城堡 2 座、2 星中型资源点 4 座、1 星小型资源点 16 座、
  神兵坛为 0 星特殊危险区，另加虎牢关、南屏关两处可占领关隘；
- 一条自北向南的河流把战场分成西岸林地/丘陵与东岸平原/矿脉；
- 河流只在中段「古渡」、北段「北坡驿」、南段「水寨村」「渡江码头」四处可涉渡；
- 两条陆路咽喉各设关隘（虎牢关扼中军西口，南屏关扼南岸东出口），
  据关者守备更高、跨关者行军与攻坚更吃力；
- 中军大帐据东岸高地，北有烽火台岭、南有泽地水寨、西隔河望古渡；
- 东关驿方向是矿冶与市井废墟，南陲是辎重仓与神兵坛，西陲是大将军营与地道要塞。
"""
from __future__ import annotations

import heapq
import math

# 30 个据点：id / 名称 / 星级 / 资源 / 坐标 / 地形；gate=True 为可占领关隘
# 坐标范围 0..15，与前端沙盘一致。
POINTS: list[dict] = [
    {"id": "p00", "name": "大城池", "star": 5, "res": "", "x": 7, "y": 6, "terrain": "plateau"},
    {"id": "p01", "name": "烽火台", "star": 3, "res": "", "x": 7, "y": 2, "terrain": "hill"},
    {"id": "p02", "name": "水寨村", "star": 4, "res": "", "x": 5, "y": 9, "terrain": "marsh"},
    {"id": "p03", "name": "粮草营", "star": 3, "res": "", "x": 10, "y": 6, "terrain": "plain"},
    {"id": "p04", "name": "古渡", "star": 1, "res": "food", "x": 4, "y": 6, "terrain": "ford"},
    {"id": "p05", "name": "采石场", "star": 1, "res": "stone", "x": 2, "y": 9, "terrain": "hill"},
    {"id": "p06", "name": "小坞村", "star": 1, "res": "food", "x": 1, "y": 2, "terrain": "forest"},
    {"id": "p07", "name": "大坞村", "star": 1, "res": "food", "x": 11, "y": 2, "terrain": "plain"},
    {"id": "p08", "name": "乡集", "star": 1, "res": "food", "x": 1, "y": 10, "terrain": "plain"},
    {"id": "p09", "name": "粮库", "star": 1, "res": "food", "x": 11, "y": 10, "terrain": "plain"},
    {"id": "p10", "name": "废弃木寨", "star": 1, "res": "stone", "x": 3, "y": 1, "terrain": "forest"},
    {"id": "p11", "name": "谷粮仓", "star": 1, "res": "food", "x": 8, "y": 12, "terrain": "marsh"},
    {"id": "p12", "name": "硫磺洞", "star": 1, "res": "stone", "x": 12, "y": 8, "terrain": "hill"},
    {"id": "p13", "name": "北坡驿", "star": 1, "res": "stone", "x": 5, "y": 3, "terrain": "forest"},
    {"id": "p14", "name": "牧马场", "star": 1, "res": "food", "x": 3, "y": 4, "terrain": "forest"},
    {"id": "p15", "name": "官道驿站", "star": 2, "res": "food", "x": 2, "y": 7, "terrain": "plain"},
    {"id": "p16", "name": "流民寨", "star": 1, "res": "food", "x": 9, "y": 9, "terrain": "plain"},
    {"id": "p17", "name": "黄铁矿洞", "star": 1, "res": "iron", "x": 10, "y": 3, "terrain": "mountain"},
    {"id": "p18", "name": "虎牢关", "star": 2, "res": "", "x": 5, "y": 5, "terrain": "pass", "gate": True},
    {"id": "p19", "name": "南屏关", "star": 2, "res": "", "x": 6, "y": 9, "terrain": "pass", "gate": True},
    {"id": "p20", "name": "海望塔", "star": 1, "res": "food", "x": 14, "y": 1, "terrain": "hill"},
    {"id": "p21", "name": "铁矿冶坊", "star": 2, "res": "iron", "x": 15, "y": 4, "terrain": "mountain"},
    {"id": "p22", "name": "市井废墟", "star": 2, "res": "", "x": 14, "y": 9, "terrain": "plain"},
    {"id": "p23", "name": "瞭望残台", "star": 2, "res": "", "x": 13, "y": 6, "terrain": "hill"},
    {"id": "p24", "name": "辎重仓", "star": 1, "res": "stone", "x": 9, "y": 14, "terrain": "forest"},
    {"id": "p25", "name": "渡江码头", "star": 4, "res": "", "x": 6, "y": 13, "terrain": "ford"},
    {"id": "p26", "name": "神兵坛", "star": 0, "res": "", "x": 12, "y": 13, "terrain": "mountain"},
    {"id": "p27", "name": "前哨营", "star": 1, "res": "iron", "x": 1, "y": 13, "terrain": "mountain"},
    {"id": "p28", "name": "大将军营", "star": 4, "res": "", "x": 1, "y": 6, "terrain": "plain"},
    {"id": "p29", "name": "地道要塞", "star": 4, "res": "", "x": 2, "y": 12, "terrain": "hill"},
]

# 关隘：扼守陆路咽喉，被敌方控制时跨关攻坚与补给都要付出额外代价。
GATE_IDS = frozenset(p["id"] for p in POINTS if p.get("gate"))

# 固定路网（无向边）：沿河谷、官道与山口铺设，避免最近邻算法造成的交叉连线。
ROADS: list[tuple[str, str]] = [
    # 中枢向外
    ("p00", "p01"), ("p00", "p02"), ("p00", "p03"), ("p00", "p16"),
    # 西口咽喉：中军—虎牢关—古渡口
    ("p00", "p18"), ("p18", "p04"),
    # 北岭与东矿
    ("p01", "p13"), ("p01", "p17"),
    # 南岸水寨
    ("p02", "p05"), ("p02", "p08"), ("p02", "p11"),
    # 南岸咽喉：水寨—南屏关—流民寨
    ("p02", "p19"), ("p19", "p16"),
    # 东岸粮道
    ("p03", "p12"), ("p03", "p16"), ("p03", "p17"),
    # 古渡与西岸官道
    ("p04", "p14"), ("p04", "p15"),
    ("p05", "p08"), ("p05", "p15"),
    # 西岸林间村落
    ("p06", "p10"), ("p06", "p14"), ("p06", "p15"),
    ("p07", "p12"), ("p07", "p17"),
    ("p08", "p15"),
    # 东南粮仓与谷粮仓
    ("p09", "p11"), ("p09", "p12"), ("p09", "p16"),
    # 林地与北坡驿
    ("p10", "p13"), ("p10", "p14"),
    ("p11", "p16"),
    ("p13", "p14"),
    ("p14", "p15"),
    # 东岸外圈：粮草营—瞭望残台—市井废墟，北接铁矿冶坊与海望塔
    ("p03", "p23"), ("p23", "p22"), ("p23", "p21"),
    ("p21", "p20"), ("p20", "p07"), ("p22", "p12"),
    # 南陲环线：市井废墟—神兵坛—辎重仓—渡江码头
    ("p22", "p26"), ("p26", "p09"), ("p26", "p24"),
    ("p24", "p11"), ("p24", "p25"), ("p25", "p02"),
    ("p25", "p27"), ("p27", "p08"),
    # 西陲：大将军营、地道要塞与外圈据点连通，形成第二层争夺带
    ("p28", "p06"), ("p28", "p15"), ("p28", "p14"),
    ("p29", "p05"), ("p29", "p08"), ("p29", "p27"),
]

# 河流两岸与渡口：跨河行动必须依托渡口/桥头，否则要承担绕行与指挥惩罚。
EAST_BANK = {"p00", "p01", "p03", "p07", "p09", "p11", "p12", "p16", "p17", "p18", "p19",
             "p20", "p21", "p22", "p23", "p24", "p26"}
WEST_BANK = {"p05", "p06", "p08", "p10", "p14", "p15", "p27", "p28", "p29"}
CROSSINGS = {"p02", "p04", "p13", "p25"}


def bank_of(pid: str) -> str:
    if pid in CROSSINGS:
        return "crossing"
    if pid in EAST_BANK:
        return "east"
    if pid in WEST_BANK:
        return "west"
    return "unknown"


def needs_crossing(owned_ids, target_id: str) -> bool:
    """从己方据点打 target 是否需要跨河（未控制任何同岸据点或渡口）。"""
    if target_id in CROSSINGS:
        return False
    target_bank = bank_of(target_id)
    if target_bank in ("east", "west"):
        for pid in owned_ids:
            if pid in CROSSINGS or bank_of(pid) == target_bank:
                return False
    return target_bank in ("east", "west")


# 开局落位：沿地图边缘与官道外侧分散，避开河流与据点本体。
SPAWN_POS: list[tuple[int, int]] = [
    (0, 4), (15, 4), (0, 11), (15, 11), (8, 0),
    (4, 0), (12, 15), (4, 15), (0, 0), (15, 0),
    (0, 15), (15, 15), (9, 4), (5, 1), (11, 12),
]

# 河流：自北向南，只在中段/北段/南段可涉渡，形成天然关隘。
RIVER: list[tuple[float, float]] = [
    (5.8, 0.0), (5.4, 2.0), (4.9, 4.0), (4.2, 6.0),
    (4.6, 8.0), (5.3, 10.0), (6.0, 12.0), (6.3, 13.5), (6.6, 15.0),
]

DEFAULT_TERRAIN = {
    "plain": {"name": "平原", "move": 1.0},
    "forest": {"name": "林地", "move": 1.4},
    "hill": {"name": "丘陵", "move": 1.6},
    "mountain": {"name": "山地", "move": 2.0},
    "marsh": {"name": "泽地", "move": 1.8},
    "ford": {"name": "渡口", "move": 1.2},
    "plateau": {"name": "高地", "move": 1.3},
    "pass": {"name": "关隘", "move": 1.9},
}


def terrain_table(cfg: dict) -> dict:
    table = dict(DEFAULT_TERRAIN)
    table.update((cfg.get("map") or {}).get("terrain") or {})
    return table


def build_neighbors() -> dict[str, list[str]]:
    """由固定路网生成双向邻接表（按 id 排序，保证确定性）。"""
    graph: dict[str, list[str]] = {p["id"]: [] for p in POINTS}
    for a, b in ROADS:
        if a in graph and b in graph:
            graph[a].append(b)
            graph[b].append(a)
    return {pid: sorted(set(ids)) for pid, ids in graph.items()}


def point_index() -> dict[str, dict]:
    return {p["id"]: p for p in POINTS}


def _move_cost(terrain: str, table: dict) -> float:
    return float((table.get(terrain) or DEFAULT_TERRAIN["plain"]).get("move", 1.0))


def edge_cost(a: dict, b: dict, cfg: dict) -> float:
    """一条路段的行程代价 = 欧氏距离 × 两端地形的平均行军系数。"""
    table = terrain_table(cfg)
    dist = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
    cost = dist * (_move_cost(a["terrain"], table) + _move_cost(b["terrain"], table)) / 2
    return round(cost, 2)


def all_edges(cfg: dict) -> list[dict]:
    """供前端绘制与调试：每条路的端点、距离与地形代价。"""
    idx = point_index()
    out = []
    for a, b in ROADS:
        pa, pb = idx.get(a), idx.get(b)
        if not pa or not pb:
            continue
        out.append({"a": a, "b": b,
                    "dist": round(math.hypot(pa["x"] - pb["x"], pa["y"] - pb["y"]), 2),
                    "cost": edge_cost(pa, pb, cfg)})
    return out


def shortest_path(start: str, end: str, cfg: dict, avoid=None) -> dict:
    """按地形代价求最短路（Dijkstra，同代价按 id 排序保证确定性）。

    avoid：不可经过的据点集合，用于绕开敌方控制的关隘。
    """
    blocked = set(avoid or ())
    idx = point_index()
    if start not in idx or end not in idx:
        return {"path": [], "cost": None}
    if start == end:
        return {"path": [start], "cost": 0.0}
    if start in blocked or end in blocked:
        return {"path": [], "cost": None}
    graph = build_neighbors()
    dist: dict[str, float] = {start: 0.0}
    prev: dict[str, str] = {}
    heap: list[tuple[float, str, str]] = [(0.0, start, start)]
    while heap:
        cur, pid, _ = heapq.heappop(heap)
        if cur > dist.get(pid, float("inf")) + 1e-9:
            continue
        if pid == end:
            break
        for nid in graph.get(pid, []):
            if nid in blocked:
                continue
            step = edge_cost(idx[pid], idx[nid], cfg)
            nxt = cur + step
            if nxt < dist.get(nid, float("inf")) - 1e-9:
                dist[nid] = nxt
                prev[nid] = pid
                heapq.heappush(heap, (nxt, nid, pid))
    if end not in dist:
        return {"path": [], "cost": None}
    path = [end]
    while path[-1] != start:
        path.append(prev[path[-1]])
    path.reverse()
    return {"path": path, "cost": round(dist[end], 2)}


def path_through(path: list[str], gate_ids=None) -> list[str]:
    """路径途经的关隘（按行进顺序）。"""
    gates = GATE_IDS if gate_ids is None else set(gate_ids)
    return [pid for pid in path if pid in gates]


def steps(start: str, end: str) -> int:
    """最少行军段数（未经地形加权，用于展示与调试）。"""
    graph = build_neighbors()
    if start not in graph:
        return -1
    dist = {start: 0}
    queue = [start]
    while queue:
        pid = queue.pop(0)
        if pid == end:
            return dist[pid]
        for nid in graph.get(pid, []):
            if nid not in dist:
                dist[nid] = dist[pid] + 1
                queue.append(nid)
    return -1
