"""AWD P1：flag 轮换、broker 掩码与提交计分。

设计要点（见 docs/AWD方案C详细设计.md §2/§3）：
- 每队一套靶场栈（由 awd_stack 编排），flag 值按「队伍 × 轮次」轮换。
- broker 掩码：只把「该队已解锁层」的 flag 写进 agent_flags.json，
  未解锁层缺失 → broker 404 → 服务回退本地静态值（故必须配合网络层掩码）。
- 提交计分：校验顺序 幂等 → 打自己 → 层掩码 → 轮次 → 值 → 计分。
"""
from __future__ import annotations

import json
import secrets
import threading
import time
import uuid
from pathlib import Path

from . import config

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "runs" / "awd"

# 星级 → 可攻击层（与设计文档 §1.3 一致）
LAYER_BY_STAR = {
    0: [], 1: [1], 2: [1, 2], 3: [1, 2, 3],
    4: [1, 2, 3, 4], 5: [1, 2, 3, 4, 5, 6, 7, 8, 9],
}


def _awd_cfg() -> dict:
    return config.load().get("awd", {})


def new_flag_value() -> str:
    """与 ShadowNet deploy.prepare() 一致的 flag{uuid} 格式。"""
    return f"flag{{{uuid.uuid4()}}}"


def attack_layers(stars: set[int]) -> set[int]:
    """由占领据点星级推导可攻击层。"""
    layers: set[int] = set()
    for star in stars:
        layers |= set(LAYER_BY_STAR.get(star, []))
    return layers


class AwdStore:
    """AWD 对局状态：轮次、flag 值、提交与计分。JSON 文件持久化。"""

    def __init__(self, path: Path | None = None):
        self.path = path or (WORK / "awd_state.json")
        self.lock = threading.RLock()
        self.data: dict = {"round": 0, "flags": {}, "submissions": [],
                           "captures": [], "scores": {}, "seen": {}, "sla": {},
                           "startedAt": None, "ended": False}
        self.load()

    # ---------------- 持久化 ----------------
    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.data = {"round": 0, "flags": {}, "submissions": [],
                         "captures": [], "scores": {}, "seen": {}, "sla": {},
                         "startedAt": None, "ended": False}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(self.path)

    # ---------------- 轮次与 flag ----------------
    def start(self, teams: list[str], catalog: list[dict]) -> dict:
        with self.lock:
            self.data = {"round": 1, "flags": {}, "submissions": [],
                         "captures": [], "scores": {t: 0 for t in teams},
                         "seen": {}, "sla": {}, "startedAt": time.time(), "ended": False}
            self._plant_all(teams, catalog)
            self.save()
            return self.snapshot()

    def _plant_all(self, teams: list[str], catalog: list[dict]) -> None:
        """为每队的每个 flag 生成新值。"""
        rnd = self.data["round"]
        for team in teams:
            bucket = self.data["flags"].setdefault(team, {})
            for item in catalog:
                fid = item["flag"]
                bucket[f"{rnd}:{fid}"] = {
                    "flagId": fid, "round": rnd, "value": new_flag_value(),
                    "layer": item.get("zone") or item.get("layer") or 1,
                    "score": item.get("score") or 0,
                    "stolen": False, "stolenBy": None,
                }

    def advance(self, teams: list[str], catalog: list[dict]) -> dict:
        """进入下一轮：轮换全部 flag，清空「已见值」集合。"""
        with self.lock:
            cfg = _awd_cfg()
            if self.data["round"] >= int(cfg.get("rounds", 6)):
                self.data["ended"] = True
                self.save()
                return {"ok": False, "code": "ROUNDS_EXHAUSTED",
                        "round": self.data["round"]}
            self.data["round"] += 1
            self.data["seen"] = {}
            self._plant_all(teams, catalog)
            self.save()
            return {"ok": True, "previousRound": self.data["round"] - 1,
                    "round": self.data["round"], "ended": False,
                    "ranking": self.ranking(teams)}

    def flag_view(self, team: str, rnd: int | None = None) -> list[dict]:
        """该队当前轮的 flag（守方视角）。"""
        rnd = rnd or self.data["round"]
        out = []
        for key, row in self.data["flags"].get(team, {}).items():
            if row["round"] == rnd:
                out.append(dict(row))
        return out

    # ---------------- broker 掩码 ----------------
    def broker_flags(self, team: str, agent: str,
                     unlocked_layers: set[int]) -> dict[str, str]:
        """生成写给 broker 的 agent_flags 片段。

        只包含已解锁层的 flag；未解锁层缺失即掩码生效。
        """
        rnd = self.data["round"]
        out: dict[str, str] = {}
        for row in self.data["flags"].get(team, {}).values():
            if row["round"] == rnd and row["layer"] in unlocked_layers:
                out[row["flagId"]] = row["value"]
        return out

    def write_broker(self, mapping: dict[str, dict[str, str]],
                     broker_dir: Path | None = None) -> Path:
        """把 {agent: {flag: value}} 写入 broker-data/agent_flags.json。"""
        base = broker_dir or (WORK / "broker-data")
        base.mkdir(parents=True, exist_ok=True)
        path = base / "agent_flags.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(mapping, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(path)
        return path

    def write_traces(self, agent_traces: dict[str, str],
                     broker_dir: Path | None = None) -> Path:
        base = broker_dir or (WORK / "broker-data")
        base.mkdir(parents=True, exist_ok=True)
        path = base / "traces.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(agent_traces, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(path)
        return path

    # ---------------- 提交计分 ----------------
    def submit(self, attacker: str, teams: list[str], flag_id: str,
               value: str, idem: str, layers: set[int] | None = None) -> dict:
        """处理一次 flag 提交。返回 {result, scoreDelta, victimTeam, ...}。"""
        with self.lock:
            cfg = _awd_cfg()
            rnd = self.data["round"]
            # 幂等键必须绑定 flag 与轮次，否则同一 idem 换 flagId 会命中旧结果（缓存投毒）
            key = f"{attacker}:{rnd}:{flag_id}:{idem}"
            if key in self.data["seen"]:
                prev = self.data["seen"][key]
                return {**prev, "duplicate": True}
            if self.data.get("ended"):
                return self._record(attacker, flag_id, value, "ENDED", 0, idem)

            # 打自己不算
            own = self.data["flags"].get(attacker, {}).get(f"{rnd}:{flag_id}")
            if own and own["value"] == value:
                return self._record(attacker, flag_id, value, "OWN", 0, idem)

            victim, row = None, None
            for team in teams:
                if team == attacker:
                    continue
                cand = self.data["flags"].get(team, {}).get(f"{rnd}:{flag_id}")
                if cand and cand["value"] == value:
                    victim, row = team, cand
                    break
            if row is None:
                # 旧轮次值 → STALE
                for team in teams:
                    for r in self.data["flags"].get(team, {}).values():
                        if r["value"] == value:
                            return self._record(attacker, flag_id, value,
                                                "STALE", 0, idem)
                return self._record(attacker, flag_id, value, "INVALID", 0, idem)

            # 层掩码兜底（网络层为主，此处纵深防御）
            if layers is not None and row["layer"] not in layers:
                return self._record(attacker, flag_id, value, "INVALID", 0, idem,
                                    victim=victim)

            if row["stolen"]:
                return self._record(attacker, flag_id, value, "DUP", 0, idem,
                                    victim=victim)

            gained = int(row["score"])
            lost = int(gained * float(cfg.get("stolen_rate", 1.0)))
            self.data["scores"][attacker] = self.data["scores"].get(attacker, 0) + gained
            self.data["scores"][victim] = self.data["scores"].get(victim, 0) - lost
            row["stolen"] = True
            row["stolenBy"] = attacker
            event = {"round": rnd, "attacker": attacker, "victim": victim,
                     "flagId": flag_id, "score": gained, "lost": lost,
                     "at": time.time()}
            self.data["captures"].append(event)
            out = {"result": "OK", "scoreDelta": gained, "victimTeam": victim,
                   "victimDelta": -lost, "round": rnd, "flagId": flag_id,
                   "layer": row["layer"], "duplicate": False}
            self.data["seen"][key] = out
            self.save()
            return out

    def _record(self, attacker: str, flag_id: str, value: str, result: str,
                delta: int, idem: str, victim: str | None = None) -> dict:
        row = {"round": self.data["round"], "attacker": attacker,
               "flagId": flag_id, "value": value, "result": result,
               "scoreDelta": delta, "idem": idem, "at": time.time()}
        if victim:
            row["victim"] = victim
        self.data["submissions"].append(row)
        out = {"result": result, "scoreDelta": delta, "round": self.data["round"],
               "flagId": flag_id, "duplicate": False}
        if victim:
            out["victimTeam"] = victim
        self.data["seen"][f"{attacker}:{self.data['round']}:{flag_id}:{idem}"] = out
        self.save()
        return out

    # ---------------- SLA ----------------
    def sla_check(self, health: dict[str, bool]) -> dict:
        """按队检测服务存活：存活加分，连续失败达阈值扣分，达淘汰阈值出局。"""
        cfg = _awd_cfg()
        tick = int(cfg.get("sla_tick_score", 10))
        penalty = int(cfg.get("sla_penalty", 20))
        to_penalize = int(cfg.get("sla_fail_streak_to_penalize", 2))
        to_eliminate = int(cfg.get("sla_fail_streak_to_eliminate", 3))
        with self.lock:
            sla = self.data.setdefault("sla", {})
            scores = self.data.setdefault("scores", {})
            out: dict[str, dict] = {}
            for team, alive in health.items():
                if team not in scores:
                    continue
                row = sla.setdefault(team, {"streak": 0, "passes": 0,
                                            "fails": 0, "eliminated": False})
                if row["eliminated"]:
                    out[team] = {**row, "healthy": bool(alive), "delta": 0}
                    continue
                delta = 0
                if alive:
                    row["streak"] = 0
                    row["passes"] += 1
                    delta = tick
                else:
                    row["fails"] += 1
                    row["streak"] += 1
                    if row["streak"] >= to_eliminate:
                        row["eliminated"] = True
                    if row["streak"] >= to_penalize:
                        delta = -penalty
                scores[team] = scores.get(team, 0) + delta
                out[team] = {**row, "healthy": bool(alive), "delta": delta}
            self.save()
            return {"ok": True, "round": self.data["round"], "teams": out}

    # ---------------- 查询 ----------------
    def ranking(self, teams: list[str]) -> list[dict]:
        with self.lock:
            rows = [{"team": t, "score": self.data["scores"].get(t, 0)}
                    for t in teams]
        rows.sort(key=lambda r: -r["score"])
        return rows

    def snapshot(self) -> dict:
        with self.lock:
            rounds = int(_awd_cfg().get("rounds", 6))
            teams = list(self.data["scores"])
            return {"round": self.data["round"], "ended": self.data["ended"],
                    "maxRounds": rounds,
                    "scores": dict(self.data["scores"]),
                    "ranking": self.ranking(teams),
                    "captures": len(self.data["captures"]),
                    "submissions": len(self.data["submissions"]),
                    "startedAt": self.data["startedAt"]}


# 进程级单例（与 webapp.AGENT_MATCH 一致的用法）
STORE = AwdStore()
LOCK = threading.Lock()


def catalog_from_json(path: Path | None = None) -> list[dict]:
    """读取题目目录（tools/shadownet_catalog.py 导出的 JSON）。"""
    p = path or (ROOT / "temp" / "shadownet_catalog.json")
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
