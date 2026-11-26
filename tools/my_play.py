"""助手本人作为「真实智能体」接入 Agent 通道，亲自跑一局验证 A1 全链。

不走 bots.py：每个动作由本脚本（我）决策，通过 HMAC 签名调用 /agent/action。
策略（含 tier 层级门与配额分配推演）：
  T1 scout: recon_area -> analyze p04 x2 (cover 90, mastered) -> build_outpost p04(1★)
            -> upgrade p04 -> 2★   (stage=1, builder/striker 解锁)
  T2 scout: analyze p04 x3 (2★, 3 模块 -> 90, mastered, tier 1->2->3)
            analyze p01 x1 (cover 30)
  T3 scout: analyze p01 x1 (cover 60 >= breach_coverage 55)
     striker: siege_engine p01 -> breach p01 (cover60 -> intel L2 -> ai32, df47.2 -> K=2)
  T4 striker: solve x2 -> BREACH_SUCCEEDED
  T5 striker: vault p01 mode=loot -> SYSTEM_LOOTED systemStar=3
     builder: upgrade p04 targetStar=3 (耗 3★ 系统) -> POINT_UPGRADED 3★ -> VAULT_MOUNTED
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tools.my_agent import Agent  # noqa: E402

BASE = os.environ.get("YL_BASE", "http://127.0.0.1:8199")
ADMIN = os.environ.get("YL_ADMIN_TOKEN", "metest123")
CRED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_my_cred.json")


def admin(path, body=None):
    import urllib.request
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else b"{}",
        headers={"Content-Type": "application/json", "X-Admin-Token": ADMIN},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode("utf-8") or "{}")


def get_agents():
    """注册 3 个角色智能体，完成模型自证，认领 t001 的对应角色。"""
    out = {}
    for role in ("scout", "builder", "striker"):
        a = Agent(base=BASE)
        reg = a.register(f"soduwork-{role}-{int(time.time()) % 100000}")
        if not reg.get("api_token"):
            raise SystemExit(f"register 失败 {role}: {reg}")
        a.token, a.secret, a.trace = reg["api_token"], reg["api_secret"], reg["trace_id"]
        a.agent_id = reg["agent_id"]
        v = a.attest()
        if not v.get("verified"):
            raise SystemExit(f"自证失败 {role}: {v}")
        out[role] = a
    return out


def do(a, skill, **params):
    r = a.act(skill, params)
    ok = r.get("ok")
    code = r.get("code", "")
    extra = {k: v for k, v in r.items() if k not in ("ok", "code")}
    print(f"    [{'OK ' if ok else 'FAIL'}] {a.role:8s} {skill:16s} {json.dumps(extra, ensure_ascii=False)[:160]}"
          + (f"  {code}" if code else ""))
    return r


def main():
    agents = get_agents()
    print("智能体就绪:", {k: v.agent_id for k, v in agents.items()})

    st = admin("/api/agent-match/start",
               {"seed": 4477, "teams": 2, "playbookMode": "disabled"})
    print("开局:", st.get("run"), "seed", (st.get("state") or {}).get("seed"))

    for role, a in agents.items():
        r = a.claim(role=role, team_id="t001")
        print(f"  认领 {role:8s} -> {json.dumps(r, ensure_ascii=False)[:120]}")

    scout, builder, striker = agents["scout"], agents["builder"], agents["striker"]

    def tick(note):
        r = scout.tick()
        s = (r.get("state") or {})
        t1 = (s.get("teams") or {}).get("t001") or {}
        ag = t1.get("agents") or {}
        q = " ".join(f"{k}:{v.get('remaining')}/{v.get('quota')}" for k, v in ag.items())
        print(f"  -- {note} tick={s.get('tick')} stage={t1.get('stage')} "
              f"tier={t1.get('analysisTier')} pool={t1.get('quotaPool')} host={t1.get('hostPoint')} "
              f"sys={t1.get('systems')} | {q}")
        return s

    # ---------------- T1 ----------------
    print("\n== 时辰 1：侦察 + 分析 1★ + 建点 + 升 2★ ==")
    do(scout, "recon_area")
    do(scout, "analyze_module", pointId="p04")
    do(scout, "analyze_module", pointId="p04")
    do(scout, "build_outpost", pointId="p04")
    do(scout, "upgrade_point", pointId="p04", targetStar=2)
    tick("T1 结束")

    # ---------------- T2 ----------------
    print("\n== 时辰 2：master 2★ 抬 tier 到 3，再分析 3★ p01 ==")
    do(scout, "analyze_module", pointId="p04")
    do(scout, "analyze_module", pointId="p04")
    do(scout, "analyze_module", pointId="p04")
    do(scout, "analyze_module", pointId="p01")
    tick("T2 结束")

    # ---------------- T3 ----------------
    print("\n== 时辰 3：把 p01 覆盖度拉到 60（intel L2 → K=2），部署攻城器械并开会话 ==")
    do(scout, "analyze_module", pointId="p01")
    do(striker, "siege_engine", pointId="p01")
    r = do(striker, "breach", pointId="p01")
    sid = r.get("sessionId")
    tick("T3 结束")

    # ---------------- T4 ----------------
    print("\n== 时辰 4：拆 K=2 层 ==")
    if sid:
        do(striker, "solve", sessionId=sid)
        do(striker, "solve", sessionId=sid)
    tick("T4 结束")

    # ---------------- T5 ----------------
    print("\n== 时辰 5：掠夺 3★ 系统 → 司工升 p04 到 3★ → 应触发挂宿主 ==")
    do(striker, "vault", pointId="p01", mode="loot")
    do(builder, "upgrade_point", pointId="p04", targetStar=3)
    s = tick("T5 结束")

    # ---------------- 结果 ----------------
    print("\n===== 终局快照 =====")
    print(json.dumps(scout.brief(s), ensure_ascii=False, indent=2)[:2000])
    with open(CRED, "w", encoding="utf-8") as f:
        json.dump({r: {"agent_id": a.agent_id, "api_token": a.token,
                       "api_secret": a.secret, "trace_id": a.trace}
                   for r, a in agents.items()}, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
