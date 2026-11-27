"""真实 Agent 客户端示例 · 一人驱三干员，对空队战局连下多城。

严格按 AGENT_TASK.md 的接口接入：注册 → 模型自证 → 认领角色 → 逐时辰行动 → 推进。
三名干员（斥候/司工/锐士）各是独立 Agent，组成 t001 协同作战；另三队空着。

用法：
    python examples/solo_agent.py --base http://127.0.0.1:8123 --ticks 40
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.request

PREFIX = "YL-"   # 模型自证答案前缀，见任务书 §4


class AgentClient:
    """单个干员的 API 客户端：注册、自证、认领、行动、推进。"""

    def __init__(self, base: str, role: str, team_id: str):
        self.base = base.rstrip("/")
        self.role = role
        self.team_id = team_id
        self.cred: dict | None = None

    # ---------- 底层请求 ----------
    def _sign(self, method: str, path: str) -> dict:
        c = self.cred
        ts = str(int(time.time()))
        nonce = secrets.token_hex(16)
        msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
        sig = hmac.new(c["api_secret"].encode(), msg.encode(), hashlib.sha256).hexdigest()
        return {"Authorization": f"Bearer {c['api_token']}", "X-Trace-Id": c["trace_id"],
                "X-Agent-Timestamp": ts, "X-Agent-Nonce": nonce, "X-Agent-Signature": sig,
                "Content-Type": "application/json"}

    def _req(self, method: str, path: str, body: dict | None = None,
             signed: bool = False, bearer: bool = False):
        h = {"Content-Type": "application/json"}
        if signed:
            h = self._sign(method, path)
        elif bearer and self.cred:
            h["Authorization"] = f"Bearer {self.cred['api_token']}"
        admin = os.environ.get("YL_ADMIN_TOKEN")
        if admin:
            # 本示例由管理员在本机驱动：推进时辰属于管理动作，需带管理口令
            h["X-Admin-Token"] = admin
        data = json.dumps(body or {}).encode()
        r = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            # 4xx/5xx 不抛异常，返回错误体（含 code/hint），便于驱动自适应
            try:
                return json.loads(e.read().decode() or "{}")
            except (json.JSONDecodeError, OSError):
                return {"ok": False, "code": f"HTTP_{e.code}"}

    # ---------- 任务书流程 ----------
    def register(self) -> dict:
        self.cred = self._req("POST", "/agent/register", {
            "model_group": "deepseek", "model_name": f"solo-{self.role}",
            "model_url": "https://api.deepseek.com/v1",
            "player_name": f"干员·{self.role}",
        })
        return self.cred

    def attest(self) -> bool:
        ch = self._req("POST", "/agent/model/challenge", {}, signed=True)
        answer = PREFIX + ch["nonce"].upper()[::-1]
        res = self._req("POST", "/agent/model/verify",
                        {"nonce": ch["nonce"], "answer": answer}, signed=True)
        return bool(res.get("verified"))

    def claim(self) -> dict:
        return self._req("POST", "/agent/claim",
                         {"role": self.role, "teamId": self.team_id}, signed=True)

    def act(self, skill: str, params: dict) -> dict:
        return self._req("POST", "/agent/action",
                         {"skill": skill, "params": params}, signed=True)

    def tick(self) -> dict:
        return self._req("POST", "/agent/tick", {}, signed=True)


def get_state(base: str, client: AgentClient) -> dict:
    return client._req("GET", "/agent/state?after=0", bearer=True)


def targets(state: dict) -> list[dict]:
    """可下手的中立 1★/2★ 据点（避开 0★ 神兵坛诱饵），按星级升序。"""
    pts = [p for p in state["points"]
           if p["owner"] is None and 1 <= p["star"] <= 2]
    pts.sort(key=lambda p: (p["star"], p["id"]))
    return pts


def cover_of(p: dict, team: str) -> float:
    return float((p.get("cover") or {}).get(team, 0.0))


def drive_scout(scout: AgentClient, state: dict, team: str, owned: int, cap: int) -> None:
    """斥候：开图 → 建并升 1★ 撬开阶段门禁 → 为 2★ 目标注情报 / 建 1★。"""
    if not state["teams"][team]["mapRevealed"]:
        scout.act("recon_area", {})
        return
    if owned >= cap:
        return
    ts = targets(state)
    mine = [p for p in state["points"] if p["owner"] == team]
    stage = state["teams"][team].get("stage", 0)
    # 1) 还没据点：先吃透并建一个 1★（分析到 55 再建）
    if not mine:
        for p in ts:
            if p["star"] == 1:
                if cover_of(p, team) >= 55:
                    scout.act("build_outpost", {"pointId": p["id"]})
                else:
                    scout.act("analyze_module", {"pointId": p["id"]})
                return
    # 2) 有点但 stage<1：把一个 1★ 升到 2★，解锁司工/锐士（stage 1）
    if stage < 1:
        for p in mine:
            if p["star"] == 1:
                scout.act("upgrade_point", {"pointId": p["id"]})
                return
    # 3) stage≥1：先走 2★ 协同链（锐士清剿+司工建），占到 2 个即转 1★ 补点
    mine2 = [p for p in mine if p["star"] == 2]
    if len(mine2) < 2:
        for p in ts:
            if p["star"] == 2 and cover_of(p, team) < 55:
                scout.act("analyze_module", {"pointId": p["id"]})
                return
    # 4) 2★ 链跑通后，建便宜的 1★ 补满上限
    for p in ts:
        if p["star"] == 1 and cover_of(p, team) >= 55:
            scout.act("build_outpost", {"pointId": p["id"]})
            return
    # 5) 给还没情报的 1★ 注情报（为建点铺路）
    for p in ts:
        if p["star"] == 1 and cover_of(p, team) < 55:
            scout.act("analyze_module", {"pointId": p["id"]})
            return


def drive_striker(striker: AgentClient, state: dict, team: str) -> None:
    """锐士：清剿 2★ 守军（情报需 ≥25），为司工建点扫清障碍。"""
    for p in targets(state):
        if p["star"] == 2 and p["militia"] > 0 and cover_of(p, team) >= 25:
            striker.act("raid_point", {"pointId": p["id"]})
            return


def drive_builder(builder: AgentClient, state: dict, team: str, owned: int, cap: int) -> None:
    """司工：守军清空 + 情报 ≥55 的 2★ 点，直接建（这是「城池」主链）。"""
    if owned >= cap:
        return
    for p in targets(state):
        if p["star"] == 2 and p["militia"] <= 0 and cover_of(p, team) >= 55:
            r = builder.act("build_outpost", {"pointId": p["id"]})
            if os.environ.get("YL_DEBUG"):
                print(f"      [builder] {p['id']} 建点 -> {r.get('ok')} {r.get('code','')}")
            return


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8123")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--teams", type=int, default=4)
    ap.add_argument("--ticks", type=int, default=40)
    ap.add_argument("--cap", type=int, default=5)   # max_owned_per_team
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    team_id = "t001"
    # 一份任务书 × 三实例：斥候/司工/锐士各一个 Agent
    trio = {role: AgentClient(args.base, role, team_id)
            for role in ("scout", "builder", "striker")}
    print("[1] 注册三干员 …")
    for role, cli in trio.items():
        c = cli.register()
        if not c.get("api_token"):
            print(f"    {role}: 注册失败 {c}")
            return
        print(f"    {role}: {c['agent_id']}")

    print("[2] 模型自证 …")
    for role, cli in trio.items():
        ok = cli.attest()
        print(f"    {role}: verified={ok}")

    print("[3] 管理员开局（4 队，另 3 队空置）…")
    trio["scout"]._req("POST", "/api/agent-match/start",
                       {"seed": args.seed, "teams": args.teams})

    print(f"[4] 三干员认领 {team_id} 三角色 …")
    for role, cli in trio.items():
        r = cli.claim()
        print(f"    {role}: team={r.get('teamId')} role={r.get('role')} ok={r.get('ok')}")

    print(f"[5] 自动作战（目标：占满 {args.cap} 点上限）…")
    owned = 0
    for t in range(1, args.ticks + 1):
        state = get_state(args.base, trio["scout"])
        if state.get("ended"):
            print(f"    T{t} 对局结束")
            break
        mine = state.get("teams", {}).get(team_id, {})
        owned = sum(1 for p in state["points"] if p["owner"] == team_id)
        # 诊断：分析等级 + 首个 2★ 目标的守军/情报
        dbg = ""
        if args.debug:
            tier = mine.get("analysisTier")
            t2 = next((p for p in state["points"] if p["star"] == 2 and p["owner"] is None), None)
            if t2:
                dbg = (f" | tier={tier} {t2['id']}军{t2['militia']}"
                       f"情{cover_of(t2, team_id)}")
        drive_scout(trio["scout"], state, team_id, owned, args.cap)
        drive_striker(trio["striker"], state, team_id)
        drive_builder(trio["builder"], state, team_id, owned, args.cap)
        trio["scout"].tick()
        state = get_state(args.base, trio["scout"])
        owned = sum(1 for p in state["points"] if p["owner"] == team_id)
        score = round(state["teams"][team_id].get("score", 0), 1)
        print(f"    T{t}: 已占 {owned}/{args.cap} 点 · 得分 {score}{dbg}")
        if owned >= args.cap:
            print(f"    ✅ 已占满 {args.cap} 点上限（连下多城达成）")
            break

    # 终局盘点
    final = get_state(args.base, trio["scout"])
    mine_pts = [p for p in final["points"] if p["owner"] == team_id]
    print("\n[6] 我方据点盘点：")
    for p in sorted(mine_pts, key=lambda x: x["id"]):
        print(f"    {p['id']} {p['name']} ({p['star']}★) 耐久 {p['durability']}")
    print(f"    合计 {len(mine_pts)} 点 · 其余 {30 - len(mine_pts)} 点仍属中立/空队")
    print(f"    我方得分 {round(final['teams'][team_id]['score'], 1)}")


if __name__ == "__main__":
    main()
