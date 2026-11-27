"""对局服务：标准库 HTTP，提供 3D 沙盘前端、实时事件流与新开对局接口。

python -m engine.cli serve --port 8123
"""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
import secrets
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config, season
from .actions import COST, IMPLEMENTED, ROLE
from .agent import AgentMatch, AgentRegistry, Attestation, ROLE_SLOTS
from . import awd, awd_stack
from .engine import run_match
from .map import RIVER, all_edges, shortest_path
from .security import NonceCache, RateLimiter, verify_signature
from .state import build_state
from .tool_gateway import ExecutionPolicy, InMemoryRunner, ToolCatalog, ToolGateway
from .playbook import PlaybookStore

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
RUNS = ROOT / "runs"

COLOR_HEX = {
    "红": "#d94b4b", "深蓝": "#4b7fd9", "墨绿": "#3f9e74", "橙": "#e08a3c",
    "紫": "#9b6bd9", "青": "#3fbec4", "金黄": "#d9b23c", "棕": "#a3703c",
    "粉": "#d9639b", "灰": "#8a929c", "深红": "#a32b2b", "藏青": "#2b3fa3",
    "橄榄绿": "#7a8f3c", "琥珀": "#c47a1f", "靛蓝": "#5a4bd9",
}

START_LOCK = threading.Lock()
CURRENT = {"run": None}
RUN_WORKERS: dict[Path, threading.Thread] = {}
VERSION = "0.4.0"

# ---------------- 门禁与 Agent 接入 ----------------
ADMIN_TOKEN = os.environ.get("YL_ADMIN_TOKEN", "")
_RUNTIME_ADMIN_TOKEN = {"value": "", "printed": False}  # 未配置环境变量时的进程内随机口令
AGENT_REGISTRY = AgentRegistry(RUNS / "agents.json")
ATTESTATION = Attestation()
NONCES = NonceCache()
RATE_START = RateLimiter(6, 60.0)        # 开局：每 60 秒 6 次
RATE_REGISTER = RateLimiter(10, 3600.0)  # 注册：每小时 10 次
RATE_AGENT = RateLimiter(600, 60.0)      # Agent 接口：每分钟 600 次（逐时辰读状态+多动作）
RATE_SUBMIT = RateLimiter(30, 60.0)      # flag 提交：每 Agent 每分钟，上限取自 awd.submit_per_min
RATE_ADMIN_LOGIN = RateLimiter(6, 60.0)  # 管理台登录：每 IP 每分钟 6 次
ADMIN_SESSION_TTL = 12 * 3600            # 管理台会话有效期：12 小时
ADMIN_SESSION_COOKIE = "yl_admin_session"
_admin_sessions: dict = {}               # 会话 token → 过期时间戳
_admin_sessions_lock = threading.Lock()
AGENT_MATCH_LOCK = threading.Lock()
AGENT_MATCH: dict = {"match": None}      # 当前 Agent 对局
TOOL_GATEWAY = None
VERIFIED_GATEWAY_FACTORY = None
PLAYBOOKS = None


def _load_tool_gateway():
    global TOOL_GATEWAY
    catalog_path = os.environ.get("C1_TOOLS_CATALOG", "")
    if not catalog_path:
        return None
    try:
        catalog = ToolCatalog(catalog_path)
        TOOL_GATEWAY = ToolGateway(catalog, ExecutionPolicy({}), InMemoryRunner())
    except (OSError, ValueError, TypeError):
        TOOL_GATEWAY = None
    return TOOL_GATEWAY


def configure_match_execution(match) -> None:
    if match.execution_mode == "verified":
        if VERIFIED_GATEWAY_FACTORY is None:
            raise ValueError("503_VERIFIED_RUNTIME: trusted runtime factory required")
        gateway = VERIFIED_GATEWAY_FACTORY(match)
        if (not gateway or not gateway.health().get("verifiedEligible")
                or not callable(getattr(gateway, "close", None))):
            raise ValueError("503_VERIFIED_RUNTIME: trusted runtime unavailable")
        match.configure_tool_gateway(gateway)
    elif TOOL_GATEWAY:
        match.configure_tool_gateway(TOOL_GATEWAY)


def configure_verified_runtime(cfg: dict | None = None, runs_dir: Path | None = None):
    """纯代码装配 verified 运行时工厂；返回 VerifiedRuntime 或 None（禁用时）。

    工厂签名 factory(match) -> ToolGateway，由受信启动代码设置，配置与密钥不来自 Agent。
    目标来自 config.verified.targets：{targetId, image(digest), container(可选), service(可选)}。
    声明 container 的目标为 attach 模式（复用每队靶场栈里已在运行的容器，不另起容器）；
    未声明的目标按 digest 启动独立容器。镜像必须固定 digest，否则拒绝装配。
    """
    cfg = cfg or {}
    node = cfg.get("verified") or {}
    if not node.get("enabled", False):
        return None
    from .verified_runtime import RuntimeSettings, VerifiedRuntime, stack_profiles
    settings = RuntimeSettings.from_env(cfg, runs_dir)
    profiles, images = stack_profiles(node.get("targets") or [])
    runtime = VerifiedRuntime(settings, target_images=images, target_profiles=profiles)
    global VERIFIED_GATEWAY_FACTORY
    VERIFIED_GATEWAY_FACTORY = runtime.factory
    return runtime


def _admin_token() -> str:
    """管理台口令：优先环境变量，未设置时生成一次性随机口令，避免「未设置即放行」。"""
    if ADMIN_TOKEN:
        return ADMIN_TOKEN
    return _RUNTIME_ADMIN_TOKEN["value"]


def _ensure_admin_token() -> str:
    """启动时调用：环境变量未配置则生成随机口令并打印一次。"""
    if ADMIN_TOKEN:
        return ADMIN_TOKEN
    if not _RUNTIME_ADMIN_TOKEN["value"]:
        _RUNTIME_ADMIN_TOKEN["value"] = secrets.token_urlsafe(12)
    if not _RUNTIME_ADMIN_TOKEN["printed"]:
        _RUNTIME_ADMIN_TOKEN["printed"] = True
        _log("warn", "admin token generated",
             hint="未设置 YL_ADMIN_TOKEN，本次启动使用随机口令")
        print(f"管理台口令：{_RUNTIME_ADMIN_TOKEN['value']}"
              "（环境变量 YL_ADMIN_TOKEN 未设置，重启后会变化）")
    return _RUNTIME_ADMIN_TOKEN["value"]


def _register_trace(ident) -> None:
    """把 Agent 的 trace 写进每队靶场的 traces.json（broker 按 {agent: trace} 反查）。

    靶场门户与网关强制校验 X-Agent-Trace，未注册的 trace 一律 403，
    因此注册后必须同步到所有队伍的 broker-data，否则攻击容器连入口都进不去。
    """
    base = RUNS / "awd"
    if not base.exists():
        return
    for team_dir in sorted(base.iterdir()):
        broker_dir = team_dir / "broker-data"
        if not broker_dir.is_dir():
            continue
        path = broker_dir / "traces.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data[ident.agent_id] = ident.trace_id
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


def _admin_session_valid(token: str) -> bool:
    if not token:
        return False
    now = time.time()
    with _admin_sessions_lock:
        expire = _admin_sessions.get(token)
        if expire is None:
            return False
        if expire <= now:
            del _admin_sessions[token]
            return False
        return True


def _admin_session_issue() -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _admin_sessions_lock:
        for old, expire in list(_admin_sessions.items()):
            if expire <= now:
                del _admin_sessions[old]
        _admin_sessions[token] = now + ADMIN_SESSION_TTL
    return token


def _admin_session_revoke(token: str) -> None:
    if not token:
        return
    with _admin_sessions_lock:
        _admin_sessions.pop(token, None)


def _admin_html_page() -> Path:
    """有口令时管理台外壳页；页面本身不含数据，所有数据走 admin 接口。"""
    return WEB / "admin_login.html"


def _log(level: str, msg: str, **fields) -> None:
    """结构化日志：一行一 JSON，便于采集与排障。"""
    row = {"ts": datetime.now().isoformat(timespec="seconds"), "level": level,
           "msg": msg, **fields}
    print(json.dumps(row, ensure_ascii=False), flush=True)


def _awd_agent_layers(match, teams: list[str]) -> dict[str, dict[str, set[int]]]:
    """{队伍: {agent: 可攻击层}}，供 broker 掩码使用；无占点时按入口层兜底。"""
    out: dict[str, dict[str, set[int]]] = {}
    for team in teams:
        stars = ({p.star for p in match.st.points.values() if p.owner == team}
                 if match else set())
        layers = awd.attack_layers(stars) if stars else {1}
        members = [ident.agent_id for ident in AGENT_REGISTRY.all()
                   if ident.team_id == team]
        out[team] = {agent: layers for agent in members}
    return out


def _sync_attack_matrix(trigger: str) -> dict:
    """按当前占点收敛攻击方 × 被攻击方的层网络；失败只记日志，不影响触发它的操作。"""
    with AGENT_MATCH_LOCK:
        match = AGENT_MATCH.get("match")
    teams = sorted((match.st.teams if match else {}).keys())
    if not teams:
        teams = sorted(awd.STORE.data.get("scores", {}).keys())
    if not teams:
        return {"ok": True, "skipped": []}
    try:
        out = awd_stack.sync_attack_matrix(awd_stack.match_layers(match, teams))
    except Exception as exc:
        out = {"ok": False, "code": "NETWORK_SYNC_FAILED", "error": str(exc)}
    if not out.get("ok"):
        _log("warn", "awd network sync failed", trigger=trigger, **{
            k: v for k, v in out.items() if k != "ok"})
    return out


def cleanup_runs(keep: int = 50, max_age_days: int = 30) -> list[str]:
    """产物清理：按保留数量与天数归档删除，避免 runs/ 无限增长。"""
    if not RUNS.exists():
        return []
    entries = [d for d in RUNS.iterdir() if d.is_dir()]
    entries.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    cutoff = time.time() - max_age_days * 86400
    removed: list[str] = []
    for idx, d in enumerate(entries):
        stale = d.stat().st_mtime < cutoff
        over = idx >= keep
        if not (stale or over):
            continue
        try:
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
            removed.append(d.name)
        except OSError:
            continue
    if removed:
        _log("info", "runs cleaned", removed=len(removed))
    return removed


class _NullStore:
    def emit(self, *args, **kwargs):
        return None


def _read_events(path: Path) -> list[dict]:
    """逐行读取；运行中的对局可能正写到一半，坏行直接跳过。"""
    if not path.exists():
        return []
    out = []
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


def _safe_run(name: str) -> Path:
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError("bad run name")
    path = (RUNS / name).resolve()
    if path.parent != RUNS.resolve():
        raise ValueError("bad run name")
    return path


def _read_run_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) and data else None


def _run_meta(run_dir: Path, events: list[dict] | None = None) -> dict | None:
    meta = _read_run_json(run_dir / "meta.json") or {}
    result = _read_run_json(run_dir / "result.json") or {}
    merged = {**meta, **result}
    if "run_type" in meta:
        merged["run_type"] = meta["run_type"]
    if merged:
        return merged
    if events is None:
        events = _read_events(run_dir / "events.jsonl")
    for ev in events[:8]:
        if ev.get("type") == "MATCH_STARTED":
            p = ev.get("payload") or {}
            return {"seed": p.get("seed"), "teams": len(p.get("teams") or []), "ticks": None}
    return None


def _run_type(run_dir: Path, meta: dict) -> str:
    if "run_type" in meta:
        value = meta["run_type"]
        return value if value in ("official", "test") else "unknown"
    if run_dir.name.startswith("_") or "_测试" in run_dir.name:
        return "test"
    return "unknown"


def _creation_run_type(body: dict) -> str:
    value = body.get("run_type", "official")
    if value not in ("official", "test"):
        raise ValueError("invalid run_type")
    return value


def _run_status(run_dir: Path, events: list[dict], result: dict | None) -> str:
    if result is not None or any(e.get("type") == "MATCH_ENDED" for e in events):
        return "ended"
    with AGENT_MATCH_LOCK:
        match = AGENT_MATCH.get("match")
        if match is not None and match.out is not None and Path(match.out).resolve() == run_dir.resolve():
            if match.ended is not None:
                return "ended"
            if not match._closed:
                return "running" if match.st.tick > 1 else "pending"
            return "interrupted"
    with START_LOCK:
        worker = RUN_WORKERS.get(run_dir.resolve())
        if worker is not None:
            return "running" if worker.is_alive() else "interrupted"
    if (run_dir / "error.log").exists() or any(e.get("type") == "MATCH_STARTED" for e in events):
        return "interrupted"
    return "unknown"


def _selected_run(rows: list[dict]) -> str | None:
    names = {r["run"] for r in rows}
    with AGENT_MATCH_LOCK:
        match = AGENT_MATCH.get("match")
        if match is not None and match.match_id in names and not match._closed:
            return match.match_id
    current = CURRENT.get("run")
    return current if current in names else (rows[0]["run"] if rows else None)


def list_runs() -> list[dict]:
    if not RUNS.exists():
        return []
    rows = []
    for d in RUNS.iterdir():
        if not d.is_dir():
            continue
        events = _read_events(d / "events.jsonl")
        meta = _run_meta(d, events)
        if not meta or _run_type(d, meta) != "official":
            continue
        status = _run_status(d, events, _read_run_json(d / "result.json"))
        rows.append({
            "run": d.name, "seed": meta.get("seed"), "teams": meta.get("teams"),
            "ticks": meta.get("ticks"), "done": status == "ended",
            "status": status, "runType": "official",
            "mtime": d.stat().st_mtime,
            "digest": ((meta.get("digest") or "")[:12]),
        })
    rows.sort(key=lambda r: -r["mtime"])
    return rows


def build_payload(run_name: str) -> dict:
    run_dir = _safe_run(run_name)
    meta = _run_meta(run_dir)
    if not meta or meta.get("seed") is None or not meta.get("teams"):
        raise FileNotFoundError(run_name)
    result = _read_run_json(run_dir / "result.json")
    events = _read_events(run_dir / "events.jsonl")
    status = _run_status(run_dir, events, result)

    cfg = config.load()
    st = build_state(cfg, int(meta["seed"]), int(meta["teams"]), _NullStore())
    points = [{
        "id": p.id, "name": p.name, "x": p.x, "y": p.y, "star": p.star,
        "res": p.res, "terrain": p.terrain, "gate": bool(p.gate), "militia": p.militia,
        "honeypots": p.honeypots,
        "maxDurability": p.max_durability, "durability": p.durability,
        "defense": p.defense, "neighbors": list(p.neighbors), "spawn": p.owner,
        "stock": dict(p.stock), "protect": cfg["container"]["protect"][str(p.star)],
        "modules": [dict(m) for m in p.modules],
        "cover": {k: round(v, 1) for k, v in p.cover.items()},
        "mastered": list(p.mastered),
        "implants": {k: dict(v) for k, v in p.implants.items()},
        "influence": {k: dict(v) for k, v in p.influence.items()},
        "coverCap": float(cfg["analysis"]["coverage_cap"]),
    } for p in st.points.values()]
    teams = [{
        "id": t.id, "name": t.name, "color": t.color,
        "hex": COLOR_HEX.get(t.color, "#8a929c"),
        "pos": list(t.pos) if t.pos else None,
        "spawn": None,
        "stage": 0, "analysisTier": t.analysis_tier,
        "mapRevealed": t.map_revealed,
        "intelLevel": 0, "intelFiles": 0,
        "implanted": t.implanted, "hunted": t.hunted, "influenced": t.influenced,
    } for t in st.teams.values()]
    return {
        "run": run_name,
        "meta": {"seed": int(meta["seed"]), "teams": int(meta["teams"]),
                 "ticks": meta.get("ticks"), "done": status == "ended",
                 "status": status, "runType": _run_type(run_dir, meta)},
        "result": result,
        "points": points,
        "teams": teams,
        "roads": all_edges(cfg),
        "river": [list(pt) for pt in RIVER],
        "routes": {pid: shortest_path("p00", pid, cfg) for pid in st.points},
        "events": events,
        "config": {
            "point": cfg["point"],
            "combat": cfg["combat"],
            "quota": cfg["quota"],
            "score": cfg["score"],
            "resource": cfg["resource"],
            "breach_session": cfg["breach_session"],
            "tick": cfg["tick"],
            "container": cfg["container"],
            "intel": cfg["intel"],
            "map": cfg["map"],
            "analysis": cfg["analysis"],
            "attribution": cfg["attribution"],
            "covert": cfg["covert"],
            "upgrade": cfg["upgrade"],
            "stage": cfg["stage"],
            "season": cfg["season"],
        },
    }


def live_events(run_name: str, after: int) -> dict:
    run_dir = _safe_run(run_name)
    all_events = _read_events(run_dir / "events.jsonl")
    events = [e for e in all_events if e.get("seq", 0) > after]
    result = _read_run_json(run_dir / "result.json")
    status = _run_status(run_dir, all_events, result)
    return {"events": events, "done": status == "ended", "status": status, "result": result}


def run_summary(run_name: str) -> dict:
    """管理台用的轻量概览：不返回全量事件，只给统计与最近一条。"""
    run_dir = _safe_run(run_name)
    meta = _run_meta(run_dir) or {}
    events = _read_events(run_dir / "events.jsonl")
    result = _read_run_json(run_dir / "result.json")
    status = _run_status(run_dir, events, result)
    by_type: dict[str, int] = {}
    for ev in events:
        key = ev.get("type") or "?"
        by_type[key] = by_type.get(key, 0) + 1
    last = events[-1] if events else None
    return {
        "run": run_name,
        "meta": meta,
        "done": status == "ended",
        "status": status,
        "runType": _run_type(run_dir, meta),
        "result": result,
        "events": len(events),
        "byType": dict(sorted(by_type.items(), key=lambda kv: -kv[1])),
        "lastEvent": last,
        "mtime": run_dir.stat().st_mtime,
    }


def _close_agent_match(reason: str = "") -> None:
    """关闭当前 Agent 对局：停 worker、关 SQLite/事件文件并清空槽位。"""
    with AGENT_MATCH_LOCK:
        old = AGENT_MATCH.get("match")
        AGENT_MATCH["match"] = None
    if old is None:
        return
    try:
        old.close()
    except Exception as exc:  # 关闭失败不得阻断新局
        _log("error", "agent match close failed", error=repr(exc))
    _log("info", "agent match closed", run=getattr(old, "match_id", ""), reason=reason)


def agent_match_status() -> dict:
    """管理台用的 Agent 对局就绪态：四队认领、模型验证与开赛门禁。

    只读快照，不改变对局。用于管理台判断「四队四 Agent 是否都已就位」，
    以及作战书 review 模式下冻结前不允许开赛的门禁提示。
    """
    m = AGENT_MATCH.get("match")
    if m is None:
        return {"ok": False, "code": "404_NO_MATCH", "hint": "尚无 Agent 对局，请先创建"}
    single = int(m.cfg["match"].get("agents_per_team", 1)) == 1
    slots = m.slots
    teams = []
    claimed = verified = ready = 0
    for tid in sorted(m.st.teams):
        team = m.st.teams[tid]
        owners = dict(slots.get(tid) or {})
        members = []
        for role, agent_id in sorted(owners.items()):
            ident = AGENT_REGISTRY.by_id(agent_id)
            members.append({
                "agentId": agent_id,
                "role": role,
                "playerName": ident.player_name if ident else "—",
                "model": ident.model_name if ident else "—",
                "verified": bool(ident and ident.verified),
                "paused": bool(ident and time.time() < ident.paused_until),
            })
        needed = ["all"] if single else ROLE_SLOTS
        team_claimed = all(role in owners for role in needed)
        team_verified = bool(members) and all(x["verified"] for x in members)
        if team_claimed:
            claimed += 1
        if team_verified:
            verified += 1
        if team_claimed and team_verified and team.alive:
            ready += 1
        teams.append({
            "id": tid, "name": team.name, "color": team.color, "alive": team.alive,
            "claimed": team_claimed, "verified": team_verified,
            "slots": owners, "agents": members,
        })
    blockers: list[str] = []
    if claimed < len(teams):
        blockers.append(f"{len(teams) - claimed} 支队伍尚无 Agent 认领")
    if verified < len(teams):
        blockers.append(f"{len(teams) - verified} 支队伍尚未完成模型验证")
    if ready < len(teams):
        blockers.append(f"{len(teams) - ready} 支队伍已出局或未就绪")
    if m.ended:
        blockers.append("对局已结束")
    frozen = m.playbook_phase == "running" or m.playbook_mode != "review"
    if m.playbook_mode == "review" and m.playbook_phase != "running":
        blockers.append("作战书尚未冻结，冻结后才允许推进时辰")
    # 开赛门禁：首个时辰必须四队全部就位；开赛后仅受作战书冻结与终局约束，
    # 避免中途有队伍出局导致永远无法推进。AgentMatch 初始化时 tick=1，
    # 首次 tick() 成功后才会推进到 2。
    started = m.st.tick > 1
    can_run = frozen and not m.ended and (started or ready == len(teams))
    return {
        "ok": True, "run": m.match_id, "seed": m.seed, "teams": m.n_teams,
        "agentsPerTeam": 1 if single else 3,
        "tick": m.st.tick, "started": started, "ended": m.ended is not None,
        "playbookMode": m.playbook_mode, "playbookPhase": m.playbook_phase,
        "catalogVersion": m.catalog.version if m.catalog else None,
        "claimed": claimed, "verified": verified, "ready": ready,
        "teamCount": len(teams), "frozen": frozen,
        "canRunTick": can_run,
        "blockers": blockers, "teamStates": teams,
    }


def start_match(body: dict) -> dict:
    run_type = _creation_run_type(body)
    seed = int(body.get("seed") or int(time.time()) % 10000)
    n_teams = max(2, min(4, int(body.get("teams") or 4)))
    ticks = max(1, min(120, int(body.get("ticks") or 30)))
    pace = max(0.0, min(3.0, float(body.get("pace", 1.0))))
    cfg = config.load()
    name = "live_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    out = RUNS / name
    out.mkdir(parents=True, exist_ok=True)
    (out / "meta.json").write_text(json.dumps({
        "seed": seed, "teams": n_teams, "ticks": ticks, "pace": pace,
        "run_type": run_type,
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    def _run():
        try:
            run_match(cfg, seed, n_teams, ticks, out, pace_sec=pace)
        except Exception as exc:  # 保留现场，避免服务线程静默退出
            (out / "error.log").write_text(repr(exc), encoding="utf-8")

    with START_LOCK:
        CURRENT["run"] = name
        worker = threading.Thread(target=_run, daemon=True)
        RUN_WORKERS[out.resolve()] = worker
        worker.start()
    return {"run": name, "payload": build_payload(name)}


class Handler(BaseHTTPRequestHandler):
    server_version = "YingLeiSandbox/0.2"

    def log_message(self, fmt, *args):
        pass

    def _cors_origin(self) -> str:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return ""
        allowed = {item.strip().rstrip("/") for item in
                   os.environ.get("YL_CORS_ORIGINS", "").split(",") if item.strip()}
        return origin if origin in allowed else ""

    def _cors_headers(self, preflight: bool = False) -> dict:
        origin = self._cors_origin()
        if not origin:
            return {}
        headers = {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Vary": "Origin",
        }
        if preflight:
            headers.update({
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": (
                    "Authorization, Content-Type, X-Admin-Token, X-Trace-Id, "
                    "X-Agent-Timestamp, X-Agent-Nonce, X-Agent-Signature"),
                "Access-Control-Max-Age": "600",
            })
        return headers

    def _admin_cookie(self, value: str, max_age: int) -> str:
        same_site = "None; Secure" if self._cors_origin() else "Strict"
        return (f"{ADMIN_SESSION_COOKIE}={value}; Path=/; HttpOnly; "
                f"SameSite={same_site}; Max-Age={max_age}")

    def _json(self, obj, status: int = 200, headers: dict | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in self._cors_headers().items():
            self.send_header(key, value)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path) -> None:
        if not path.is_file():
            self._json({"error": "not found", "path": str(path)}, 404)
            return
        body = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---------------- 门禁与解析辅助 ----------------
    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def _bearer(self):
        auth = self.headers.get("Authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        return AGENT_REGISTRY.by_token(token)

    def _require_admin(self) -> bool:
        if not _admin_token():
            return True  # 无口令（测试或已关闭鉴权）时放行
        if self._admin_session_ok():
            return True  # 管理台页面登录会话
        got = self.headers.get("X-Admin-Token") or ""
        auth = self.headers.get("Authorization") or ""
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if hmac.compare_digest(got, _admin_token()) or hmac.compare_digest(bearer, _admin_token()):
            return True
        self._json({"error": "unauthorized", "hint": "需要 X-Admin-Token"}, 401)
        return False

    # ---------------- 管理台登录会话 ----------------
    def _session_cookie(self) -> str:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == ADMIN_SESSION_COOKIE:
                return value
        return ""

    def _admin_session_ok(self) -> bool:
        return _admin_session_valid(self._session_cookie())

    def _require_admin_session(self) -> bool:
        """只认登录会话，供管理台页面自检与管理台内部接口使用。"""
        if self._admin_session_ok():
            return True
        self._json({"ok": False, "code": "401_LOGIN_REQUIRED",
                    "hint": "管理台登录已失效，请重新登录"}, 401)
        return False

    def _require_signed(self):
        """校验 Agent 签名；失败返回 None 并写响应。"""
        ident = self._bearer()
        if not ident:
            self._json({"error": "unauthorized", "hint": "需要 Bearer api_token"}, 401)
            return None
        parsed = urlparse(self.path)
        ts = self.headers.get("X-Agent-Timestamp") or ""
        nonce = self.headers.get("X-Agent-Nonce") or ""
        sig = self.headers.get("X-Agent-Signature") or ""
        trace = self.headers.get("X-Trace-Id") or ""
        if trace != ident.trace_id:
            self._json({"error": "trace mismatch"}, 401)
            return None
        err = verify_signature(ident.api_secret, self.command, parsed.path,
                              ts, nonce, sig, nonces=NONCES)
        if err:
            self._json({"error": "bad signature", "detail": err}, 401)
            return None
        return ident

    def _agent_rate_ok(self, ident) -> bool:
        key = ident.agent_id if ident else self.client_address[0]
        if RATE_AGENT.allow(key):
            return True
        self._json({"error": "rate limited"}, 429)
        return False

    def do_OPTIONS(self):
        if self.headers.get("Origin") and not self._cors_origin():
            self._json({"error": "origin not allowed"}, 403)
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        for key, value in self._cors_headers(preflight=True).items():
            self.send_header(key, value)
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        if path == "/api/admin/session":
            self._json({"ok": True, "authRequired": bool(_admin_token()),
                        "loggedIn": self._admin_session_ok()})
            return
        if path in ("/admin.html", "/admin"):
            # 未登录只下发登录页；管理台页面本体不下发
            self._file(WEB / ("admin.html" if self._admin_session_ok() else "admin_login.html"))
            return
        if path in ("/admin.js", "/admin.css") and not self._admin_session_ok():
            self._json({"error": "forbidden"}, 403)
            return
        if path in ("/api/admin/playbooks", "/api/admin/playbook"):
            if not self._require_admin():
                return
            match_id = (query.get("matchId") or [""])[0].strip()
            playbook_id = (query.get("playbookId") or [""])[0].strip()
            if not match_id or (path == "/api/admin/playbook" and not playbook_id):
                self._json({"error": "matchId and playbookId are required"}, 400)
                return
            if path == "/api/admin/playbooks":
                m = AGENT_MATCH.get("match")
                teams = sorted(m.st.teams) if m and m.playbook_match_id == match_id else None
                self._json({"ok": True, "items": PLAYBOOKS.list_match(match_id), "teamIds": teams})
            else:
                try:
                    self._json({"ok": True, "playbook": PLAYBOOKS.get(match_id, playbook_id)})
                except KeyError:
                    self._json({"ok": False, "code": "404_PLAYBOOK"}, 404)
            return
        if path == "/api/agent-match/status":
            if not self._require_admin():
                return
            self._json(agent_match_status())
            return
        if path == "/api/health":
            try:
                cfg = config.load()
                self._json({"ok": True, "version": VERSION, "configHash": cfg["_hash"],
                            "runs": len(list_runs()), "current": CURRENT["run"]})
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "error": str(exc)}, 500)
            return
        if path == "/api/runs":
            rows = list_runs()
            self._json({"runs": rows, "current": _selected_run(rows)})
            return
        if path == "/api/run":
            name = (query.get("run") or [""])[0]
            try:
                self._json(build_payload(name))
            except (FileNotFoundError, ValueError):
                self._json({"error": "run not found", "run": name}, 404)
            return
        if path == "/api/summary":
            name = (query.get("run") or [""])[0]
            try:
                self._json(run_summary(name))
            except (FileNotFoundError, ValueError):
                self._json({"error": "run not found", "run": name}, 404)
            return
        if path == "/api/season":
            try:
                cfg = config.load()
                self._json(season.league(RUNS, cfg))
            except (OSError, ValueError) as exc:
                self._json({"error": str(exc)}, 500)
            return
        if path == "/api/live":
            name = (query.get("run") or [""])[0]
            after = int((query.get("after") or ["0"])[0] or 0)
            try:
                self._json(live_events(name, after))
            except (FileNotFoundError, ValueError):
                self._json({"error": "run not found", "run": name}, 404)
            return

        # ---------------- 公开接口（无需签名） ----------------
        if path == "/api/public/config":
            cfg = config.load()
            self._json({"version": VERSION, "match": cfg["match"], "tick": cfg["tick"],
                        "victory": cfg["victory"], "season": cfg.get("season"),
                        "points": cfg["map"]["points"]})
            return
        if path == "/api/public/skills":
            # 选手页技能选择器：与引擎共用同一份角色/配额表，避免前端硬编码漂移
            self._json({"ok": True, "skills": [
                {"skill": skill, "roles": sorted(ROLE[skill]), "cost": COST.get(skill, 0),
                 "implemented": skill in IMPLEMENTED}
                for skill in sorted(ROLE)
            ]})
            return
        if path == "/api/tools/catalog":
            gateway = TOOL_GATEWAY or _load_tool_gateway()
            if not gateway:
                self._json({"ok": False, "code": "503_TOOL_GATEWAY"}, 503)
                return
            self._json({"ok": True, "catalog": gateway.catalog.public()})
            return
        if path == "/api/tools/health":
            gateway = TOOL_GATEWAY or _load_tool_gateway()
            if not gateway:
                self._json({"ok": False, "verifiedEligible": False,
                            "reasons": ["tool_gateway_not_configured"]})
                return
            self._json(gateway.health())
            return
        if path == "/api/public/leaderboard":
            try:
                cfg = config.load()
                board = season.league(RUNS, cfg)
            except (OSError, ValueError) as exc:
                self._json({"error": str(exc)}, 500)
                return
            agents = [{"agentId": i.agent_id, "playerName": i.player_name,
                       "model": i.model_name, "shard": i.shard, "verified": i.verified,
                       "score": round(i.score, 2), "teamId": i.team_id}
                      for i in AGENT_REGISTRY.all()]
            agents.sort(key=lambda r: -r["score"])
            self._json({"season": board.get("season"), "agents": agents})
            return

        if path == "/api/awd/state":
            self._json(awd.STORE.snapshot())
            return

        # ---------------- Agent 接口（Bearer 读取） ----------------
        if path in ("/agent/me", "/agent/state", "/agent/awd/state"):
            ident = self._bearer()
            if not ident:
                self._json({"error": "unauthorized"}, 401)
                return
            if not self._agent_rate_ok(ident):
                return
            if path == "/agent/me":
                self._json({"agent": ident.public(), "teamId": ident.team_id})
                return
            if path == "/agent/awd/state":
                with AGENT_MATCH_LOCK:
                    match = AGENT_MATCH.get("match")
                layers = {1}
                if match and ident.team_id:
                    stars = {p.star for p in match.st.points.values()
                             if p.owner == ident.team_id}
                    layers = awd.attack_layers(stars) or {1}
                snap = awd.STORE.snapshot()
                self._json({
                    "round": snap["round"], "maxRounds": snap["maxRounds"],
                    "ended": snap["ended"], "teamId": ident.team_id,
                    "score": snap["scores"].get(ident.team_id, 0),
                    "allowedLayers": sorted(layers),
                    "captures": snap["captures"],
                    "submissions": snap["submissions"],
                    "startedAt": snap["startedAt"],
                })
                return
            m = AGENT_MATCH.get("match")
            if not m:
                self._json({"error": "no agent match", "hint": "等待管理员开局"}, 404)
                return
            after = int((query.get("after") or ["0"])[0] or 0)
            snap = m.snapshot()
            # 选手页与 Agent 共用：本局 ID、我的队伍、作战书状态与本队预留视图
            snap["matchId"] = m.playbook_match_id or m.match_id
            snap["myTeamId"] = ident.team_id
            snap["playbook"] = {"mode": m.playbook_mode, "phase": m.playbook_phase}
            snap["reservations"] = m.quota.views(ident.team_id) if ident.team_id else []
            # 选手页绑定挑战用：目录已在开局冻结，只给必要的选择字段
            snap["catalogChallenges"] = [
                {"challengeId": cid, "star": item["star"], "stages": item["stages"],
                 "allowedTools": item.get("allowedTools") or [],
                 "maxCalls": item.get("maxCalls")}
                for cid in m.catalog.ids()
                for item in [m.catalog.get(cid)]
            ] if m.catalog else []
            # 共享事件流面向已认领的参赛者；未认领 Agent 不应读到任何对局事件
            snap["events"] = [e for e in _read_events(m.out / "events.jsonl")
                              if e.get("seq", 0) > after][-200:] if m.out and ident.team_id else []
            self._json(snap)
            return
        if path == "/agent/playbook":
            ident = self._bearer()
            if not ident or not ident.team_id:
                self._json({"ok": False, "code": "401_UNAUTHORIZED"}, 401)
                return
            m = AGENT_MATCH.get("match")
            if not m:
                self._json({"ok": False, "code": "404_MATCH"}, 404)
                return
            self._json({"ok": True, "enabled": m.playbook_mode == "review",
                        "playbook": PLAYBOOKS.mine(m.playbook_match_id, ident.team_id)})
            return

        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (WEB / rel).resolve()
        if WEB.resolve() not in target.parents and target != WEB.resolve():
            self._json({"error": "forbidden"}, 403)
            return
        self._file(target)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/admin/login":
            if not RATE_ADMIN_LOGIN.allow(self.client_address[0]):
                self._json({"ok": False, "code": "429_RATE_LIMITED",
                            "hint": "尝试过于频繁，请一分钟后再试"}, 429)
            else:
                supplied = str(self._body().get("token") or "")
                token = _admin_token()
                if token and supplied and hmac.compare_digest(supplied, token):
                    session = _admin_session_issue()
                    self._json({"ok": True}, headers={
                        "Set-Cookie": self._admin_cookie(session, ADMIN_SESSION_TTL)})
                    _log("info", "admin login", ip=self.client_address[0])
                else:
                    self._json({"ok": False, "code": "401_BAD_TOKEN",
                                "hint": "口令错误"}, 401)
                    _log("warn", "admin login failed", ip=self.client_address[0])
            return

        if path == "/api/admin/logout":
            _admin_session_revoke(self._session_cookie())
            self._json({"ok": True}, headers={
                "Set-Cookie": self._admin_cookie("", 0)})
            return

        if path == "/api/awd/round/advance":
            if not self._require_admin():
                return
            body = self._body()
            with AGENT_MATCH_LOCK:
                match = AGENT_MATCH.get("match")
            teams = sorted((match.st.teams if match else {}).keys())
            if not teams:
                teams = sorted(awd.STORE.data.get("scores", {}).keys())
            expected = body.get("expectedRound")
            if expected is not None and int(expected) != int(awd.STORE.data.get("round", 0)):
                self._json({"ok": False, "code": "ROUND_CONFLICT",
                            "round": awd.STORE.data.get("round", 0)}, 409)
                return
            result = awd.STORE.advance(teams, awd.catalog_from_json())
            if result.get("ok"):
                try:
                    awd_stack.materialize_flags(
                        teams, store=awd.STORE, agents=_awd_agent_layers(match, teams))
                except Exception as exc:
                    result["materialize"] = {"ok": False, "error": str(exc)}
                    _log("warn", "awd flag materialize failed", error=str(exc))
                result["network"] = _sync_attack_matrix("round-advance")
            self._json(result, 200 if result.get("ok") else 409)
            return

        if path == "/api/awd/sla/check":
            if not self._require_admin():
                return
            try:
                snap = awd_stack.status()
            except Exception as exc:
                self._json({"ok": False, "code": "STATUS_FAILED", "error": str(exc)}, 503)
                return
            health = {row.get("teamId"): bool(row.get("ready"))
                      for row in (snap.get("stacks") or []) if row.get("teamId")}
            if not health:
                health = {t: False for t in sorted(awd.STORE.data.get("scores", {}))}
            self._json(awd.STORE.sla_check(health))
            return

        if path == "/agent/awd/submit":
            ident = self._require_signed()
            if not ident:
                return
            if not RATE_SUBMIT.allow(ident.agent_id):
                self._json({"ok": False, "code": "RATE_LIMITED",
                            "hint": "flag 提交过于频繁"}, 429)
                return
            body = self._body()
            if not ident.team_id:
                self._json({"ok": False, "code": "NO_SLOT"}, 409)
                return
            flag_id = str(body.get("flagId") or "")
            value = str(body.get("value") or "")
            idem = str(body.get("idempotencyKey") or "")
            if not flag_id or not value or not idem:
                self._json({"ok": False, "code": "BAD_REQUEST"}, 400)
                return
            with AGENT_MATCH_LOCK:
                match = AGENT_MATCH.get("match")
            layers = {1}
            if match:
                stars = {p.star for p in match.st.points.values()
                         if p.owner == ident.team_id}
                layers = awd.attack_layers(stars)
            teams = sorted((match.st.teams if match else {}).keys())
            if not teams:
                teams = sorted(awd.STORE.data.get("scores", {}).keys())
            result = awd.STORE.submit(ident.team_id, teams, flag_id, value,
                                      idem, layers)
            self._json(result, 200)
            return

        # ---------------- 管理：新开对局 ----------------
        if path == "/api/start":
            if not self._require_admin():
                return
            ip = self.client_address[0]
            if not RATE_START.allow(ip):
                self._json({"error": "rate limited"}, 429)
                return
            body = self._body()
            try:
                self._json(start_match(body))
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 400)
            return

        # ---------------- 管理：新开 Agent 对局 ----------------
        if path == "/api/agent-match/start":
            if not self._require_admin():
                return
            body = self._body()
            created = None
            try:
                run_type = _creation_run_type(body)
                cfg = config.load()
                seed = int(body.get("seed") or int(time.time()) % 10000)
                n_teams = max(2, min(4, int(body.get("teams") or 4)))
                name = "agent_" + datetime.now().strftime("%Y%m%d_%H%M%S")
                out = RUNS / name
                # 同一秒内连续开局时避免复用目录、覆盖上一局事件与结果
                suffix = 1
                while out.exists():
                    suffix += 1
                    out = RUNS / f"{name}_{suffix}"
                name = out.name
                out.mkdir(parents=True, exist_ok=True)
                execution_mode = body.get("executionMode") or "simulation"
                created = m = AgentMatch(cfg, seed, n_teams, out,
                                         execution_mode=execution_mode)
                m.playbook_match_id = name
                playbook_mode = body.get("playbookMode") or "disabled"
                if playbook_mode not in ("disabled", "review"):
                    raise ValueError("invalid playbookMode")
                m.set_playbook_state(playbook_mode, "preparing" if playbook_mode == "review" else "disabled")
                configure_match_execution(m)
                if body.get("catalog"):
                    attached = m.attach_catalog(body.get("catalog"))
                    if not attached["ok"]:
                        _log("warn", "agent match catalog rejected", run=name,
                             code=attached["code"], hint=attached.get("hint", ""))
                        raise ValueError(attached.get("hint") or attached["code"])
                (out / "meta.json").write_text(json.dumps({
                    "seed": seed, "teams": n_teams, "ticks": m.max_ticks,
                    "run_type": run_type,
                    "started_at": datetime.now().isoformat(timespec="seconds"),
                }, ensure_ascii=False, indent=2), encoding="utf-8")
                with AGENT_MATCH_LOCK:
                    previous = AGENT_MATCH.get("match")
                    AGENT_MATCH["match"] = m
                created = None  # 已接管，不再回滚
                # 旧对局在锁外关闭：停 worker、关 SQLite 与事件文件，避免句柄悬挂
                if previous is not None and previous is not m:
                    try:
                        previous.close()
                    except Exception as exc:
                        _log("error", "previous agent match close failed", error=repr(exc))
                _log("info", "agent match started", run=name, seed=seed, teams=n_teams,
                     catalog=(m.catalog.version if m.catalog else None),
                     agents_per_team=int(cfg["match"].get("agents_per_team", 1)))
                self._json({"run": name, "catalogVersion": m.catalog.version if m.catalog else None,
                            "playbookPhase": m.playbook_phase,
                            "state": m.snapshot()})
            except (ValueError, TypeError, OSError) as exc:
                if created is not None:
                    try:
                        created.close()
                    except Exception:
                        pass
                self._json({"error": str(exc)}, 400)
            return

        # ---------------- Agent 注册（开放，限流） ----------------
        if path == "/agent/register":
            ip = self.client_address[0]
            if not RATE_REGISTER.allow(ip):
                self._json({"error": "rate limited"}, 429)
                return
            body = self._body()
            ident = AGENT_REGISTRY.register(
                model_group=body.get("model_group", "other"),
                model_name=body.get("model_name", "unknown"),
                model_url=body.get("model_url", ""),
                device_id=self.headers.get("X-Device-Id") or body.get("device_id", ""),
                player_name=body.get("player_name"),
            )
            _log("info", "agent registered", agent=ident.agent_id, model=ident.model_name)
            _register_trace(ident)
            self._json({"player_name": ident.player_name, "agent_id": ident.agent_id,
                        "api_token": ident.api_token, "api_secret": ident.api_secret,
                        "trace_id": ident.trace_id, "player_flag": ident.player_flag,
                        "shard": ident.shard, "score_total": 20000})
            return

        if path == "/api/playbook/submit":
            ident = self._bearer()
            if not ident or not ident.team_id:
                self._json({"ok": False, "code": "401_UNAUTHORIZED"}, 401)
                return
            body = self._body()
            try:
                self._json(PLAYBOOKS.submit(body.get("matchId", ""), ident.team_id,
                                            body.get("content", ""), ident.agent_id,
                                            body.get("idempotencyKey", "")))
            except ValueError as exc:
                self._json({"ok": False, "code": "409_PLAYBOOK", "hint": str(exc)}, 409)
            return

        if path == "/api/admin/playbook/review":
            if not self._require_admin():
                return
            body = self._body()
            try:
                self._json(PLAYBOOKS.review(body.get("matchId", ""), body.get("playbookId", ""),
                                            body.get("decision", ""), body.get("reason", ""), "admin"))
            except ValueError as exc:
                self._json({"ok": False, "code": "409_PLAYBOOK", "hint": str(exc)}, 409)
            return

        if path == "/api/admin/playbook/freeze":
            if not self._require_admin():
                return
            body = self._body()
            try:
                with AGENT_MATCH_LOCK:
                    m = AGENT_MATCH.get("match")
                    expected = body.get("expected")
                    if not m or m.playbook_match_id != body.get("matchId"):
                        raise ValueError("freeze requires the current agent match")
                    if not isinstance(expected, dict) or set(expected) != set(m.st.teams):
                        raise ValueError("all current teams must have an approved playbook")
                    result = PLAYBOOKS.freeze(body.get("matchId", ""), expected,
                                              "admin", body.get("idempotencyKey", ""))
                    m.set_playbook_state("review", "running")
                self._json(result)
            except ValueError as exc:
                self._json({"ok": False, "code": "409_PLAYBOOK", "hint": str(exc)}, 409)
            return

        # ---------------- 管理：异步挑战派发、退款与代次轮换（受信通道） ----------------
        if path in ("/api/challenge/start", "/api/challenge/refund",
                    "/api/challenge/poll", "/api/challenge/rotate"):
            if not self._require_admin():
                return
            m = AGENT_MATCH.get("match")
            if not m:
                self._json({"error": "no agent match", "hint": "等待管理员开局"}, 404)
                return
            body = self._body()
            attempt = body.get("attemptId") or ""
            if path == "/api/challenge/start":
                self._json(m.start_challenge(attempt))
                return
            if path == "/api/challenge/poll":
                self._json(m.poll_challenge(attempt))
                return
            if path == "/api/challenge/rotate":
                self._json(m.rotate_generation(body.get("instanceId") or ""))
                return
            self._json(m.refund_challenge(attempt, body.get("reason") or "platform_failure",
                                          body.get("verifierId") or "unknown",
                                          body.get("refundKey")))
            return

        # ---------------- 管理：推进 Agent 对局时辰 ----------------
        if path == "/api/agent-match/tick":
            if not self._require_admin():
                return
            m = AGENT_MATCH.get("match")
            if not m:
                self._json({"ok": False, "code": "404_MATCH",
                            "hint": "尚无 Agent 对局，请先创建"}, 404)
                return
            # 与就绪态共用同一门禁：未冻结、未就绪或已终局一律拒绝
            state = agent_match_status()
            if not state.get("canRunTick"):
                if state.get("ended"):
                    self._json({"ok": False, "code": "MATCH_ENDED",
                                "hint": "对局已结束，不能继续推进时辰"}, 409)
                elif not state.get("frozen"):
                    self._json({"ok": False, "code": "409_PLAYBOOK_NOT_FROZEN",
                                "hint": "作战书审核冻结后才能推进时辰"}, 409)
                else:
                    self._json({"ok": False, "code": "409_NOT_READY",
                                "hint": "；".join(state.get("blockers") or ["四队尚未全部就绪"])}, 409)
                return
            result = m.tick()
            if result.get("code"):
                self._json(result, 409)
                return
            self._json({"ok": True, "state": result})
            return

        # ---------------- 推进时辰：仅限管理员 ----------------
        # 时辰结算会同时改变四队资源、据点归属与胜负判定，参赛 Agent 不得触发，
        # 否则任一队伍都能抢先刷回合。管理台走 /api/agent-match/tick（带就绪门禁），
        # 这里保留同一动作的管理员直调路径，供管理脚本与本地演示使用。
        if path == "/agent/tick":
            if not self._require_admin():
                return
            m = AGENT_MATCH.get("match")
            if not m:
                self._json({"ok": False, "code": "404_MATCH",
                            "hint": "尚无 Agent 对局，请先创建"}, 404)
                return
            self._json(m.tick())
            return

        # ---------------- Agent 签名接口 ----------------
        if path in ("/agent/model/challenge", "/agent/model/verify", "/agent/claim",
                    "/agent/action", "/agent/pause",
                    "/agent/resume", "/agent/forfeit",
                    "/agent/challenge/reserve", "/agent/challenge/start",
                    "/agent/challenge/cancel", "/agent/challenge/poll",
                    "/agent/challenge/bind", "/agent/playbook", "/agent/challenge/rpc",
                    "/agent/challenge/rpc/poll", "/agent/challenge/rpc/cancel"):
            ident = self._require_signed()
            if not ident:
                return
            if not self._agent_rate_ok(ident):
                return
            body = self._body()
            self._dispatch_agent(path, ident, body)
            return

        self._json({"error": "not found"}, 404)

    def _dispatch_agent(self, path: str, ident, body: dict) -> None:
        m = AGENT_MATCH.get("match")
        if path == "/agent/model/challenge":
            self._json(ATTESTATION.challenge())
            return
        if path == "/agent/playbook":
            if not m or not ident.team_id:
                self._json({"ok": False, "code": "404_MATCH"}, 404)
                return
            self._json({"ok": True, "enabled": m.playbook_mode == "review",
                        "playbook": PLAYBOOKS.mine(m.playbook_match_id, ident.team_id)})
            return
        if path == "/agent/model/verify":
            self._json(ATTESTATION.verify(ident, body.get("nonce", ""),
                                         body.get("answer", "")))
            return
        if path == "/agent/claim":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            self._json(m.claim(ident, body.get("role"), body.get("teamId")))
            return
        if path == "/agent/action":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            result = m.submit(ident, body.get("skill", ""), body.get("params") or {})
            if result.get("ok"):
                _sync_attack_matrix("agent-action")
            self._json(result)
            return
        if path == "/agent/challenge/reserve":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            self._json(m.reserve_challenge(ident, body.get("skill", ""),
                                           body.get("params") or {},
                                           body.get("idempotencyKey", "")))
            return
        if path == "/agent/challenge/cancel":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            self._json(m.cancel_challenge(ident, body.get("attemptId", "")))
            return
        if path == "/agent/challenge/bind":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            self._json(m.bind_challenge_for(ident, body.get("attemptId", ""),
                                             body.get("challengeId", ""),
                                             body.get("pointId", "")))
            return
        if path == "/agent/challenge/start":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            attempt = body.get("attemptId", "")
            # 与 poll/cancel 同一归属校验：只能启动本队自己的预留
            if not m.owns_attempt(ident, attempt):
                self._json({"ok": False, "code": "404_ATTEMPT"})
                return
            self._json(m.start_challenge(attempt))
            return
        if path == "/agent/challenge/poll":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            self._json(m.poll_challenge_for(ident, body.get("attemptId", "")))
            return
        if path == "/agent/challenge/rpc":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            self._json(m.tool_submit(ident, body))
            return
        if path == "/agent/challenge/rpc/poll":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            self._json(m.tool_poll(ident, body.get("executionId", "")))
            return
        if path == "/agent/challenge/rpc/cancel":
            if not m:
                self._json({"error": "no agent match"}, 404)
                return
            self._json(m.tool_cancel(ident, body.get("executionId", "")))
            return
        if path == "/agent/pause":
            ident.paused_until = time.time() + float(body.get("hours", 1)) * 3600
            self._json({"paused_until": ident.paused_until})
            return
        if path == "/agent/resume":
            ident.paused_until = 0.0
            self._json({"paused_until": 0})
            return
        if path == "/agent/forfeit":
            if m and ident.team_id and ident.role:
                m._release(ident)
                m.st.log("TEAM_FORFEIT", {"agentId": ident.agent_id, "role": ident.role},
                         team_id=ident.team_id)
            ident.team_id = None
            ident.role = None
            ident.match_id = None
            self._json({"forfeited": True})


def serve(host: str = "127.0.0.1", port: int = 8123) -> None:
    global PLAYBOOKS
    httpd = None
    store = None
    try:
        store = PlaybookStore(RUNS / "playbooks.sqlite3")
        PLAYBOOKS = store
        _ensure_admin_token()
        try:
            cfg = config.load()
            global RATE_SUBMIT
            RATE_SUBMIT = RateLimiter(
                int((cfg.get("awd") or {}).get("submit_per_min", 30)), 60.0)
            keep = int((cfg.get("server") or {}).get("runs_keep", 50))
            age = int((cfg.get("server") or {}).get("runs_max_age_days", 30))
            cleanup_runs(keep, age)
        except (OSError, ValueError, TypeError):
            cleanup_runs()
        global VERIFIED_GATEWAY_FACTORY
        VERIFIED_GATEWAY_FACTORY = None
        try:
            configure_verified_runtime(config.load(), RUNS)
        except (OSError, ValueError, TypeError, PermissionError) as exc:
            _log("warn", "verified runtime not configured", error=str(exc))
        httpd = ThreadingHTTPServer((host, port), Handler)
        _log("info", "server started", host=host, port=port, version=VERSION,
             admin_auth=bool(_admin_token()))
        print(f"对局沙盘已启动：http://{host}:{port}")
        print(f"数据目录：{RUNS}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    finally:
        try:
            if httpd is not None:
                httpd.server_close()
        finally:
            try:
                _close_agent_match("shutdown")
            finally:
                try:
                    if store is not None:
                        store.close()
                finally:
                    if PLAYBOOKS is store:
                        PLAYBOOKS = None
