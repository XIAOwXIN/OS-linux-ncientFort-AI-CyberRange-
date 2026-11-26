"""赛季榜：Elo 跨场累计、每日预算扣分结算、段位与全勤。

不写可变账本：每次按需扫描 runs/*/result.json + events.jsonl 推导，天然幂等，
也避免后台线程与读取端的并发写风险。
"""
from __future__ import annotations

import json
from pathlib import Path

from .map import POINTS

# 「同源/多账号夺山」：只盯 4★ 中军大帐的撞车，普通据点的队内争抢不算作弊
CAPITAL_IDS = frozenset(p["id"] for p in POINTS if int(p.get("star", 0)) >= 4)

# 读盘缓存：目录内容签名不变就不重算，管理台 4s 轮询不扫全量事件
_CACHE: dict[str, dict] = {}


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _read_events(path: Path) -> list[dict]:
    """逐行容错读取；运行中的对局可能正写到一半，坏行直接跳过。"""
    out: list[dict] = []
    if not path.exists():
        return out
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return out
    return out


def factor(cfg: dict, elo: float) -> float:
    """Elo 公平系数：1 + span×(Elo-基线)/400，夹逼在 [floor, ceil]。"""
    s = cfg["season"]
    start = float(s["elo_start"])
    raw = 1.0 + float(s["elo_factor_span"]) * (float(elo) - start) / 400.0
    return max(float(s["elo_factor_floor"]), min(float(s["elo_factor_ceil"]), raw))


def elo_update(ratings: dict[str, float], scores: dict[str, float], k: float,
               start: float = 1500.0) -> dict[str, float]:
    """两两对局结算：并列 S=0.5，按 (n-1) 归一，结果与输入顺序无关。"""
    ids = sorted(scores)
    base = {tid: float(ratings.get(tid, start)) for tid in ids}
    if len(ids) < 2:
        return {tid: round(base[tid], 2) for tid in ids}
    delta = {tid: 0.0 for tid in ids}
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            diff = max(-800.0, min(800.0, base[b] - base[a]))
            expect = 1.0 / (1.0 + 10 ** (diff / 400.0))
            actual = 1.0 if scores[a] > scores[b] else 0.0 if scores[a] < scores[b] else 0.5
            delta[a] += float(k) * (actual - expect)
            delta[b] += float(k) * ((1.0 - actual) - (1.0 - expect))
    return {tid: round(base[tid] + delta[tid] / (len(ids) - 1), 2) for tid in ids}


def tier(cfg: dict, score: float) -> str:
    """段位：按赛季分阈值取最高一档。"""
    rows = sorted(cfg["season"]["tiers"], key=lambda t: float(t.get("min", 0)))
    name = rows[0].get("name", "—") if rows else "—"
    for row in rows:
        if float(score) >= float(row.get("min", 0)):
            name = row.get("name", name)
    return name


def _penalty_kind(ev: dict) -> tuple[str | None, str | None]:
    """事件 →（扣分类型, 被扣队伍）。只认可证实的行为，正常失败不误伤。"""
    kind_type = ev.get("type")
    payload = ev.get("payload") or {}
    team = ev.get("team_id")
    if kind_type == "RECON_SCAN" and payload.get("fake"):
        return "honeypot", team
    if kind_type == "COUNTER_RECON":
        return "scan", payload.get("target")
    if kind_type == "AUTH_DENIED":
        return "invalid", team
    if kind_type == "PRECOND_FAILED" and payload.get("code") == "410_PRECOND":
        return "invalid", team
    if kind_type == "CONFLICT":
        target = payload.get("target")
        if target in (None, "", "None") or target not in CAPITAL_IDS:
            return None, None
        return "multi_account", team
    return None, None


def _deductions(cfg: dict, events: list[dict], raw: dict[str, float]) -> tuple[dict, dict]:
    """按 (队, 类型, 赛程日) 计数：每类每日最多计 daily_limit_per_type 次。"""
    pen = cfg["season"]["penalty"]
    base = float(pen["base"])
    rates = pen["rates"]
    cap = float(pen["cap_per_hit"])
    limit = int(pen["daily_limit_per_type"])
    per_day = int(cfg["season"]["ticks_per_day"])
    counts: dict[tuple[str, str, int], int] = {}
    totals = {tid: 0.0 for tid in raw}
    detail: dict[str, dict[str, int]] = {tid: {} for tid in raw}
    for ev in events:
        kind, tid = _penalty_kind(ev)
        if not kind or not tid:
            continue
        day = (max(1, int(ev.get("tick") or 0)) - 1) // per_day if per_day > 0 else 0
        key = (tid, kind, day)
        if counts.get(key, 0) >= limit:
            continue
        counts[key] = counts.get(key, 0) + 1
        if kind == "multi_account":
            amount = float(rates[kind]) * max(0.0, float(raw.get(tid, 0.0)))
        else:
            amount = float(rates[kind]) * base
        totals[tid] = totals.get(tid, 0.0) + min(amount, cap)
        bucket = detail.setdefault(tid, {})
        bucket[kind] = bucket.get(kind, 0) + 1
    return ({tid: round(v, 2) for tid, v in totals.items()},
            {tid: detail[tid] for tid in totals})


def snapshot(run_dir: str | Path, cfg: dict) -> dict | None:
    """单场快照：原始分 + 扣分，尚未套 Elo。未完成或坏盘返回 None。"""
    run_dir = Path(run_dir)
    result = _read_json(run_dir / "result.json")
    if not result or not result.get("ranking"):
        return None
    meta = _read_json(run_dir / "meta.json") or {}
    raw = {row["team_id"]: float(row.get("score", 0.0)) for row in result["ranking"]}
    names = {row["team_id"]: row.get("name", row["team_id"]) for row in result["ranking"]}
    events = _read_events(run_dir / "events.jsonl")
    totals, detail = _deductions(cfg, events, raw)
    try:
        mtime = (run_dir / "result.json").stat().st_mtime
    except OSError:
        mtime = 0.0
    return {
        "run": run_dir.name,
        "seed": result.get("seed"),
        "teams": result.get("teams"),
        "ticks": result.get("ticks"),
        "reason": result.get("reason"),
        "champion": result.get("champion"),
        "configHash": result.get("config_hash"),
        "startedAt": meta.get("started_at"),
        "mtime": mtime,
        "raw": raw,
        "names": names,
        "deductions": totals,
        "detail": detail,
        "events": len(events),
    }


def _start_key(snap: dict) -> tuple:
    """时间序：优先 meta.started_at，其次文件时间，末位目录名。"""
    if snap.get("startedAt"):
        return (0, str(snap["startedAt"]), snap["run"])
    return (1, f"{float(snap.get('mtime') or 0):020.6f}", snap["run"])


def _signature(runs_dir: Path, cfg: dict) -> tuple:
    items = []
    if runs_dir.exists():
        for d in runs_dir.iterdir():
            f = d / "result.json"
            if d.is_dir() and f.exists():
                try:
                    st = f.stat()
                except OSError:
                    continue
                items.append((d.name, st.st_mtime_ns, st.st_size))
    return (cfg.get("_hash"), tuple(sorted(items)))


def league(runs_dir: str | Path, cfg: dict) -> dict:
    """赛季榜：扫描全部已完成对局，按时间顺序累计 Elo 并生成排名分。"""
    runs_dir = Path(runs_dir)
    key = str(runs_dir.resolve())
    sig = _signature(runs_dir, cfg)
    cached = _CACHE.get(key)
    if cached and cached.get("sig") == sig:
        return cached["value"]

    season = cfg["season"]
    start = float(season["elo_start"])
    k = float(season["elo_k"])
    window = max(1, int(season["matches"]))
    snaps, excluded = [], 0
    if runs_dir.exists():
        for d in sorted(runs_dir.iterdir()):
            if not d.is_dir():
                continue
            snap = snapshot(d, cfg)
            if snap is None:
                continue
            if snap["configHash"] != cfg.get("_hash"):
                excluded += 1
                continue
            snaps.append(snap)
    snaps.sort(key=_start_key)

    ratings: dict[str, float] = {}
    agg: dict[str, dict] = {}
    runs: list[dict] = []
    for snap in snaps:
        scores = snap["raw"]
        ids = sorted(scores)
        for tid in ids:
            ratings.setdefault(tid, start)
        before = {tid: ratings[tid] for tid in ids}
        combat_scores = {tid: float(scores[tid]) - float(snap["deductions"].get(tid, 0.0))
                         for tid in ids}
        after = elo_update(before, combat_scores, k, start)
        rows = []
        for tid in ids:
            raw = float(scores[tid])
            ded = float(snap["deductions"].get(tid, 0.0))
            combat = round(raw - ded, 2)
            fac = round(factor(cfg, before[tid]), 4)
            rank_score = round(combat * fac, 2)
            ratings[tid] = after[tid]
            slot = agg.setdefault(tid, {"name": snap["names"].get(tid, tid),
                                        "history": [], "combat": 0.0, "net": 0.0,
                                        "deductions": 0.0, "matches": 0})
            slot["name"] = snap["names"].get(tid, slot["name"])
            slot["history"].append(rank_score)
            slot["combat"] += combat
            slot["net"] += raw
            slot["deductions"] += ded
            slot["matches"] += 1
            slot["elo"] = after[tid]
            rows.append({"teamId": tid, "name": slot["name"], "raw": round(raw, 2),
                         "deductions": round(ded, 2),
                         "detail": snap["detail"].get(tid, {}),
                         "combat": combat, "eloBefore": before[tid],
                         "eloAfter": after[tid], "factor": fac,
                         "rankScore": rank_score})
        runs.append({"run": snap["run"], "seed": snap["seed"], "teams": snap["teams"],
                     "ticks": snap["ticks"], "reason": snap["reason"],
                     "champion": snap["champion"], "startedAt": snap["startedAt"],
                     "rows": rows})

    def _key(tid: str) -> tuple:
        recent = agg[tid]["history"][-window:]
        score = round(sum(recent) / len(recent), 2) if recent else 0.0
        return (-score, -round(agg[tid]["combat"], 2), -round(agg[tid]["net"], 2), tid)

    ordered = sorted(agg, key=_key)
    rows: list[dict] = []
    prev_key = None
    rank = 0
    for pos, tid in enumerate(ordered, start=1):
        slot = agg[tid]
        recent = slot["history"][-window:]
        season_score = round(sum(recent) / len(recent), 2) if recent else 0.0
        key_tuple = (-season_score, -round(slot["combat"], 2), -round(slot["net"], 2))
        if key_tuple != prev_key:
            rank = pos
            prev_key = key_tuple
        rows.append({"rank": rank, "teamId": tid, "name": slot["name"],
                     "tier": tier(cfg, season_score), "seasonScore": season_score,
                     "matches": slot["matches"], "fullAttendance": slot["matches"] >= window,
                     "combat": round(slot["combat"], 2), "net": round(slot["net"], 2),
                     "deductions": round(slot["deductions"], 2),
                     "elo": round(slot.get("elo", start), 2), "factor": round(factor(cfg, slot.get("elo", start)), 4),
                     "recent": recent})

    value = {
        "season": {"id": season.get("id", "season"), "matches": window,
                   "ticksPerDay": int(season["ticks_per_day"]),
                   "dailyBudget": float(season["daily_budget"]),
                   "eloStart": start, "eloK": k,
                   "runs": len(snaps), "excluded": excluded},
        "rows": rows,
        "runs": runs[-window:],
    }
    _CACHE[key] = {"sig": sig, "value": value}
    return value
