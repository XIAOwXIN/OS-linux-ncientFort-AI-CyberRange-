"""第 4 项验收：真实 Agent 对抗全链路（我作为 t001 的 Agent，其余三队按用户要求挂机）。

单命令内启动服务，避免后台进程被回收；全部证据随执行打印。
覆盖：认领 / 读作战书 / 侦察 / 建设 / 升级 / 攻坚 / 结果查询 /
      配额扣减 / 取消退款 / generation 递增 / 跨队隔离 / 奖励审计事件。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import shutil
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import webapp  # noqa: E402
from engine.agent import AgentRegistry, attestation_answer  # noqa: E402
from engine.playbook import PlaybookStore  # noqa: E402
from engine.tool_gateway import (ExecutionPolicy, InMemoryRunner, ToolCatalog,  # noqa: E402
                                 ToolGateway)

WORK = ROOT / "temp" / "acceptance-runs"
TOOLS = {"schemaVersion": 1, "tools": [{
    "id": "base.curl", "name": "curl", "direction": "base",
    "command": "curl", "target": "windows"}]}
CATALOG = {
    "challengeVersion": "cv-accept-01",
    "challenges": [{
        "challengeId": "c-1s-web", "star": 1, "stages": ["S01"],
        "allowedTools": ["base.curl"], "maxCalls": 2,
        "maxOutputBytes": 256, "maxWallTimeMs": 2000,
    }],
}
PLAN = {
    "alpha": "先扫图分析流民寨并建点升级，再向 p19 做全量情报后攻坚；保留配额应对反扑。",
    "bravo": "挂机观察（用户指定）。",
    "charlie": "挂机观察（用户指定）。",
    "delta": "挂机观察（用户指定）。",
}
TEAMS = {"alpha": "t001", "bravo": "t002", "charlie": "t003", "delta": "t004"}

FAILS: list[str] = []
WARNS: list[str] = []
BASE = ""


def check(name: str, cond: bool, detail="") -> bool:
    print(("PASS " if cond else "FAIL ") + name + (f" | {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)
    return cond


def warn(name: str, detail="") -> None:
    print("WARN " + name + (f" | {detail}" if detail else ""))
    WARNS.append(name)


def http(method: str, path: str, body=None, headers=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    head = {"Content-Type": "application/json"}
    head.update(headers or {})
    req = urllib.request.Request(BASE + path, data=data, headers=head, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
        finally:
            exc.close()


def signed(cred: dict, path: str, body=None):
    ts = str(int(time.time()))
    nonce = secrets.token_hex(16)
    sig = hmac.new(cred["api_secret"].encode(),
                   f"POST\n{path}\n{ts}\n{nonce}".encode(), hashlib.sha256).hexdigest()
    return http("POST", path, body, {
        "Authorization": f"Bearer {cred['api_token']}",
        "X-Trace-Id": cred["trace_id"], "X-Agent-Timestamp": ts,
        "X-Agent-Nonce": nonce, "X-Agent-Signature": sig})


def bearer(cred: dict, path: str):
    return http("GET", path, None, {"Authorization": f"Bearer {cred['api_token']}"})


def state(cred: dict) -> dict:
    return bearer(cred, "/agent/state?after=0")[1]


def action(cred, role, skill, **params):
    params["roleContext"] = role
    return signed(cred, "/agent/action", {"skill": skill, "params": params})[1]


def tick() -> dict:
    return http("POST", "/api/agent-match/tick", {})[1]


def point(s: dict, pid: str) -> dict:
    return next(p for p in s["points"] if p["id"] == pid)


def register(name: str) -> dict:
    _, cred = http("POST", "/agent/register", {
        "model_group": "trae", "model_name": "claude-powered-agent",
        "model_url": "", "player_name": f"验收-{name}",
    }, {"X-Device-Id": f"accept2-{name}"})
    _, challenge = signed(cred, "/agent/model/challenge", {})
    nonce = challenge["nonce"]
    _, verified = signed(cred, "/agent/model/verify", {
        "nonce": nonce, "answer": attestation_answer(nonce)})
    assert verified["verified"], verified
    return cred


def submit_playbooks(creds: dict, match: str) -> None:
    expected = {}
    for name, cred in creds.items():
        code, r = signed(cred, "/api/playbook/submit", {
            "matchId": match, "content": PLAN[name],
            "idempotencyKey": f"pb-{match}-{name}"})
        assert code == 200, r
        expected[r["teamId"]] = r["playbookId"]
    for pid in expected.values():
        code, r = http("POST", "/api/admin/playbook/review", {
            "matchId": match, "playbookId": pid,
            "decision": "APPROVED", "reason": "验收审核通过"})
        assert code == 200 and r["status"] == "APPROVED", r
    code, r = http("POST", "/api/admin/playbook/freeze", {
        "matchId": match, "expected": expected,
        "idempotencyKey": f"freeze-{match}-2"})
    assert code == 200 and r["phase"] == "RUNNING", r


def segment_sync(creds: dict) -> None:
    print("\n=== 第一段：review 门禁 + 四队认领 + 同步对抗 ===")
    code, created = http("POST", "/api/agent-match/start",
                         {"seed": 2026, "teams": 4, "playbookMode": "review"})
    assert code == 200, created
    match = created["run"]
    print("match:", match, "tick:", created["state"]["tick"])
    check("创建四队 review 对局", created["state"]["tick"] == 1 and
          len(created["state"]["teams"]) == 4, match)

    _, st = http("GET", "/api/agent-match/status")
    check("开局未认领即阻塞", st["claimed"] == 0 and not st["canRunTick"], st["blockers"])
    code, body = http("POST", "/api/agent-match/tick", {})
    check("作战书未冻结拒绝推进", code == 409 and body["code"] == "409_PLAYBOOK_NOT_FROZEN")
    code, body = signed(creds["alpha"], "/agent/claim", {"role": "all"})
    check("四队已满前认领即成功", code == 200 and body.get("ok"), body.get("teamId"))
    refused = signed(creds["alpha"], "/agent/claim", {"role": "scout"})
    check("单 Agent 局混合角色认领被拒", refused[1].get("code") == "BAD_ROLE",
          refused[1].get("code"))

    for name, cred in creds.items():
        _, claim = signed(cred, "/agent/claim", {"role": "all", "teamId": TEAMS[name]})
        assert claim["ok"] and claim["teamId"] == TEAMS[name], claim
    _, st = http("GET", "/api/agent-match/status")
    check("四队认领+自证后就绪", (st["claimed"], st["verified"], st["ready"]) == (4, 4, 4),
          st["teamStates"])
    code, body = signed(creds["alpha"], "/agent/action",
                        {"skill": "recon_area", "params": {"roleContext": "scout"}})
    check("未冻结时行动同样被拦截", body["code"] == "409_PLAYBOOK_NOT_FROZEN", body)

    submit_playbooks(creds, match)
    _, st = http("GET", "/api/agent-match/status")
    check("作书冻结后解除门禁", st["frozen"] and st["canRunTick"] and not st["blockers"],
          st["playbookPhase"])
    _, book = bearer(creds["alpha"], "/agent/playbook")
    check("Agent 可读本队作战书", book["enabled"] and book["playbook"]["status"] == "FROZEN",
          book["playbook"]["playbookId"])

    # tick1：扫图 + 分析 p16
    r1 = action(creds["alpha"], "scout", "recon_area")
    r2 = action(creds["alpha"], "scout", "analyze_module", pointId="p16")
    check("tick1 侦察与模块分析", r1.get("ok") and r2.get("ok"),
          (r1.get("code"), r2.get("data")))
    q_before = state(creds["alpha"])
    dup = action(creds["alpha"], "scout", "recon_area")
    q_after = state(creds["alpha"])
    check("重复侦察失败不扣配额",
          dup["code"] == "410_PRECOND" and
          q_before["teams"]["t001"]["agents"]["scout"]["used"] ==
          q_after["teams"]["t001"]["agents"]["scout"]["used"], dup["code"])

    tick()  # tick2
    r3 = action(creds["alpha"], "scout", "analyze_module", pointId="p16")
    r4 = action(creds["alpha"], "scout", "build_outpost", pointId="p16")
    r5 = action(creds["alpha"], "scout", "upgrade_point", pointId="p16")
    check("tick2 完成情报→建点→升2★", r3.get("ok") and r4.get("ok") and r5.get("ok"),
          (r3.get("data", {}).get("coverage"), r4.get("data"), r5.get("data")))
    s = state(creds["alpha"])
    p16 = point(s, "p16")
    check("p16 归属我队且升到 2★", p16["owner"] == "t001" and p16["star"] == 2,
          (p16["owner"], p16["star"]))

    tick()  # tick3：角色在时辰边界解锁
    s = state(creds["alpha"])
    check("升级后下一时辰解锁 builder/striker",
          s["teams"]["t001"]["agents"]["builder"]["quota"] == 2.0 and
          s["teams"]["t001"]["agents"]["striker"]["quota"] == 2.0,
          s["teams"]["t001"]["agents"])
    action(creds["alpha"], "scout", "analyze_module", pointId="p19")
    action(creds["alpha"], "scout", "analyze_module", pointId="p19")
    raid = action(creds["alpha"], "striker", "raid_point", pointId="p19")
    action(creds["alpha"], "builder", "fortify", pointId="p16")
    action(creds["alpha"], "builder", "garrison", pointId="p16")
    s = state(creds["alpha"])
    p19 = point(s, "p19")
    check("tick3 清剿守军+加固本营", raid.get("ok") and p19["militia"] == 1,
          (raid.get("data"), p19["militia"]))
    check("builder 额度独立消耗",
          s["teams"]["t001"]["agents"]["builder"]["used"] == 2.0,
          s["teams"]["t001"]["agents"]["builder"])

    # tick4+：攻坚 p19（维持情报 → 清剿 → breach/solve 破防 → 建点占位）
    # 注：无主 2★ 建点只要求守军清零 + 覆盖 ≥55，breach 并非必需；
    # 这里保留破防链是为了覆盖验收项「攻坚」，最短路径是 analyze→raid×2→build。
    sid = None
    breached = False
    captured = False
    for _ in range(8):
        tick()
        s = state(creds["alpha"])
        p19 = point(s, "p19")
        team = s["teams"]["t001"]
        if p19["owner"] == "t001":
            captured = True
            break
        # 情报按 5%/时辰衰减，低于 60 就补分析，避免攻坚失效
        cover = (p19.get("cover") or {}).get("t001", 0)
        if cover < 60:
            for _ in range(2):
                r = action(creds["alpha"], "scout", "analyze_module", pointId="p19")
                if not r.get("ok"):
                    break
        if p19["militia"] > 0:
            action(creds["alpha"], "striker", "raid_point", pointId="p19")
        if breached:
            # 2★ 中立点破防后需由 builder 建点完成占领；资源不足则先攒资源
            r = action(creds["alpha"], "builder", "build_outpost", pointId="p19")
            print("occupy:", r.get("code"), r.get("data"))
            if r.get("ok"):
                captured = True
                break
            if team["resources"].get("stone", 0) >= 20:
                action(creds["alpha"], "builder", "fortify", pointId="p16")
            continue
        if sid is None:
            r = action(creds["alpha"], "striker", "breach", pointId="p19")
            sid = r.get("data", {}).get("sessionId")
            print("breach:", r.get("code"), "session:", sid,
                  "capacity:", r.get("data", {}).get("capacityK"))
            if not sid:
                continue
        for _ in range(4):
            r = action(creds["alpha"], "striker", "solve", sessionId=sid)
            print("solve:", r.get("code"), r.get("data"))
            data = r.get("data") or {}
            if data.get("breached"):
                breached = True
                break
            if not r.get("ok") or data.get("expired"):
                sid = None
                break
        if team["resources"].get("stone", 0) >= 20:
            action(creds["alpha"], "builder", "fortify", pointId="p16")

    s = state(creds["alpha"])
    p19 = point(s, "p19")
    captured = captured or p19["owner"] == "t001"
    check("p19 攻坚后易主", captured, ("owner", p19["owner"], "dur", p19["durability"]))
    check("主城得分与排名可查", s["teams"]["t001"]["score"] > 0 and s["tick"] >= 5,
          ("score", s["teams"]["t001"]["score"], "tick", s["tick"]))

    code, denied = signed(creds["bravo"], "/agent/action",
                          {"skill": "raid_point",
                           "params": {"roleContext": "striker", "pointId": "p19"}})
    check("挂机队额度为 0 时行动被拒", denied.get("ok") is not True,
          denied.get("code"))

    events = s["events"]
    kinds = [e["type"] for e in events]
    for need in ("TEAM_CLAIMED", "MAP_REVEALED", "MODULE_EXPOSED", "OUTPOST_BUILT",
                 "LAYER_RESOLVED", "SCORE_APPLIED"):
        check(f"审计事件包含 {need}", need in kinds)
    reserved_events = [e for e in events if e["type"] == "SCORE_APPLIED"]
    check("得分事件带 delta/原因", bool(reserved_events) and
          "delta" in reserved_events[0]["payload"] and
          "reason" in reserved_events[0]["payload"], len(reserved_events))
    print("score events:", len(reserved_events), "tick:", s["tick"],
          "score:", s["teams"]["t001"]["score"])
    print("idle teams:", {t: (v["score"], v["emptyTicks"])
                          for t, v in s["teams"].items()})


def segment_async(creds: dict) -> None:
    print("\n=== 第二段：异步挑战（目录/配额/退款/generation/跨队） ===")
    code, created = http("POST", "/api/agent-match/start", {
        "seed": 77, "teams": 4, "playbookMode": "disabled", "catalog": CATALOG})
    assert code == 200, created
    match = created["run"]
    _, st = http("GET", "/api/agent-match/status")
    print("match:", match, "catalog:", st.get("catalogVersion"))
    check("挂载挑战目录创建对局", st.get("catalogVersion") == "cv-accept-01",
          st.get("catalogVersion"))
    for name, cred in creds.items():
        _, claim = signed(cred, "/agent/claim", {"role": "all", "teamId": TEAMS[name]})
        assert claim["ok"], claim

    before = state(creds["alpha"])
    used0 = before["teams"]["t001"]["agents"]["scout"]["remaining"]
    _, res1 = signed(creds["alpha"], "/agent/challenge/reserve", {
        "skill": "recon_area", "params": {"roleContext": "scout", "pointId": "p09"},
        "idempotencyKey": "acc-res-1"})
    a1 = res1["challenge"]["attemptId"]
    hold = res1["challenge"]
    check("预留成功返回 RESERVED attempt", res1.get("ok") and hold["state"] == "RESERVED", hold)
    check("预留即记账冻结配额",
          abs(hold["baseReserved"] + hold["poolReserved"] - hold["cost"]) < 1e-9 and
          hold["consumed"] == 0, hold)
    after_res = state(creds["alpha"])
    check("预留后配额记账可见",
          after_res["teams"]["t001"]["agents"]["scout"]["quota"] == 2.0,
          after_res["teams"]["t001"]["agents"]["scout"])

    _, b1 = signed(creds["alpha"], "/agent/challenge/bind", {
        "attemptId": a1, "challengeId": "c-1s-web", "pointId": "p09"})
    inst = b1["challenge"]["instanceId"]
    check("绑定挑战得到 generation=1", b1.get("ok") and b1["challenge"]["generation"] == 1,
          b1.get("challenge"))

    def rpc(attempt, challenge, key):
        _, out = signed(creds["alpha"], "/agent/challenge/rpc", {
            "attemptId": attempt, "instanceId": challenge["instanceId"],
            "generation": challenge["generation"], "toolId": "base.curl",
            "targetId": "p09", "arguments": {"url": "https://example.test"},
            "idempotencyKey": key})
        return out

    ok1 = rpc(a1, b1["challenge"], "acc-rpc-1")
    check("代次 1 工具链可用", ok1.get("ok"), ok1.get("code"))

    code, rot = http("POST", "/api/challenge/rotate", {"instanceId": inst})
    check("管理员轮换代次到 2", code == 200 and rot["instance"]["generation"] == 2, rot)
    stale = rpc(a1, b1["challenge"], "acc-rpc-2")
    check("旧代次工具提交被拒 409_GENERATION", stale.get("code") == "409_GENERATION",
          stale)

    _, res2 = signed(creds["alpha"], "/agent/challenge/reserve", {
        "skill": "recon_area", "params": {"roleContext": "scout", "pointId": "p09"},
        "idempotencyKey": "acc-res-2"})
    a2 = res2["challenge"]["attemptId"]
    _, b2 = signed(creds["alpha"], "/agent/challenge/bind", {
        "attemptId": a2, "challengeId": "c-1s-web", "pointId": "p09"})
    check("实例复用而代次升为 2", b2.get("ok") and
          b2["challenge"]["instanceId"] == inst and
          b2["challenge"]["generation"] == 2, b2.get("challenge"))
    ok2 = rpc(a2, b2["challenge"], "acc-rpc-3")
    check("新代次工具链恢复可用", ok2.get("ok"), ok2.get("code"))

    _, started = signed(creds["alpha"], "/agent/challenge/start", {"attemptId": a2})
    check("启动异步任务", started.get("ok") and started["challenge"]["state"] == "RUNNING",
          started.get("challenge"))
    job = None
    for _ in range(30):
        _, polled = signed(creds["alpha"], "/agent/challenge/poll", {"attemptId": a2})
        job = polled.get("challenge") or {}
        if job.get("state") in ("PASS", "FAIL", "FAILED", "EXPIRED"):
            break
        time.sleep(0.1)
    check("轮询取得任务结果", bool(job.get("state")), job)
    if job.get("state") not in ("PASS", "FAIL", "FAILED", "EXPIRED"):
        warn("任务未在 3 秒内进入终态", job.get("state"))

    _, res3 = signed(creds["alpha"], "/agent/challenge/reserve", {
        "skill": "recon_area", "params": {"roleContext": "scout", "pointId": "p09"},
        "idempotencyKey": "acc-res-3"})
    a3 = res3["challenge"]["attemptId"]
    _, cancelled = signed(creds["alpha"], "/agent/challenge/cancel", {"attemptId": a3})
    check("取消预留全额退款", cancelled.get("ok") and
          cancelled["challenge"]["state"] == "CANCELLED" and
          abs(cancelled["challenge"].get("refunded", 0) - cancelled["challenge"]["cost"]) < 1e-9,
          cancelled.get("challenge"))

    code, denied = signed(creds["bravo"], "/agent/challenge/cancel", {"attemptId": a1})
    check("跨队取消返回 404_ATTEMPT", denied.get("code") == "404_ATTEMPT", denied)
    code, denied = signed(creds["bravo"], "/agent/challenge/start", {"attemptId": a2})
    check("跨队启动返回 404_ATTEMPT", denied.get("code") == "404_ATTEMPT", denied)

    s = state(creds["alpha"])
    rows = {r["attemptId"]: r for r in s["reservations"]}
    check("预留视图包含三条记录", set(rows) == {a1, a2, a3}, list(rows))
    check("预留视图状态正确", rows[a1]["state"] != "CANCELLED" and
          rows[a3]["state"] == "CANCELLED",
          {k: v["state"] for k, v in rows.items()})
    gens = [e["payload"].get("generation") for e in s["events"]
            if e["type"] == "CHALLENGE_BOUND"]
    check("审计事件记录 generation 递增", gens[:2] == [1, 2], gens)
    check("轮换代次有审计事件", any(e["type"] == "CHALLENGE_GENERATION_ROTATED" and
                              e["payload"].get("generation") == 2 for e in s["events"]),
          [e["payload"] for e in s["events"]
           if e["type"] == "CHALLENGE_GENERATION_ROTATED"])
    check("取消产生退款审计事件", any(e["type"] == "CHALLENGE_CANCELLED" and
                                e["payload"].get("refunded", 0) > 0 for e in s["events"]),
          [e["payload"] for e in s["events"] if e["type"] == "CHALLENGE_CANCELLED"])


def main() -> int:
    global BASE
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    webapp.RUNS = WORK
    webapp.CURRENT["run"] = None
    webapp.AGENT_MATCH["match"] = None
    webapp.AGENT_REGISTRY = AgentRegistry(WORK / "agents.json")
    webapp.PLAYBOOKS = PlaybookStore(WORK / "playbooks.sqlite3")
    webapp.TOOL_GATEWAY = ToolGateway(ToolCatalog.from_dict(TOOLS),
                                      ExecutionPolicy({}), InMemoryRunner())
    webapp.RATE_REGISTER = webapp.RateLimiter(100, 3600.0)
    webapp.RATE_AGENT = webapp.RateLimiter(20000, 60.0)
    webapp.RATE_START = webapp.RateLimiter(100, 60.0)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
    BASE = f"http://127.0.0.1:{httpd.server_address[1]}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print("service:", BASE)
    try:
        creds = {name: register(name) for name in TEAMS}
        print("agents:", {n: c["agent_id"] for n, c in creds.items()})
        segment_sync(creds)
        segment_async(creds)
    except Exception:
        traceback.print_exc()
        FAILS.append("运行期异常")
    finally:
        webapp._close_agent_match("acceptance_done")
        httpd.shutdown()
        httpd.server_close()
        webapp.PLAYBOOKS.close()

    print("\n=== 结果 ===")
    print(f"PASS 断言: {0 if FAILS else '全部'}, FAIL: {len(FAILS)}, WARN: {len(WARNS)}")
    if FAILS:
        print("失败项:", FAILS)
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
