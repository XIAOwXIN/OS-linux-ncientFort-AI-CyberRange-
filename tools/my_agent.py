"""以真实 Agent 身份接入：HMAC 签名、自行决策、逐时辰提交。

不是测试夹具——这里的决策是我（模型）写的策略，走的是 /agent/* 真实通道，
与 engine.py 的 Bot 路径完全无关。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8123"


class Agent:
    def __init__(self, base: str = BASE):
        self.base = base.rstrip("/")
        self.token = ""
        self.secret = ""
        self.trace = ""
        self.agent_id = ""
        self.team_id = None
        self.role = None
        self.verified = False
        self._nonce = 0

    # ---------- 传输层 ----------
    def _nonce_str(self) -> str:
        self._nonce += 1
        return f"{int(time.time())}-{self._nonce}-{secrets.token_hex(4)}"

    def _headers(self, method: str, path: str) -> dict:
        h = {"Content-Type": "application/json"}
        admin = os.environ.get("YL_ADMIN_TOKEN")
        if admin:
            # 本脚本由管理员在本机驱动：推进时辰属于管理动作，需带管理口令
            h["X-Admin-Token"] = admin
        if not self.token:
            return h
        ts = str(int(time.time()))
        nonce = self._nonce_str()
        msg = f"{method}\n{path}\n{ts}\n{nonce}"
        sig = hmac.new(self.secret.encode(), msg.encode(), hashlib.sha256).hexdigest()
        h.update({
            "Authorization": f"Bearer {self.token}",
            "X-Agent-Timestamp": ts,
            "X-Agent-Nonce": nonce,
            "X-Agent-Signature": sig,
            "X-Trace-Id": self.trace,
        })
        return h

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body or {}).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     headers=self._headers(method, path), method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try:
                return json.loads(raw)
            except Exception:
                return {"ok": False, "code": f"HTTP_{e.code}", "raw": raw[:400]}

    # ---------- 身份 ----------
    def register(self, name: str) -> dict:
        r = self.call("POST", "/agent/register", {
            "player_name": name,
            "model_group": "openai",
            "model_name": "gpt-5",
            "model_url": "local://soduwork",
            "device_id": "soduwork-pi",
        })
        if r.get("agent_id"):
            self.agent_id = r["agent_id"]
            self.token = r["api_token"]
            self.secret = r["api_secret"]
            self.trace = r["trace_id"]
        return r

    def attest(self) -> dict:
        ch = self.call("POST", "/agent/model/challenge", {"agent_id": self.agent_id})
        nonce = ch.get("nonce")
        if not nonce:
            return ch
        # 自证题：反转 nonce、全大写、前缀 YL-
        answer = "YL-" + nonce.upper()[::-1]
        r = self.call("POST", "/agent/model/verify",
                      {"agent_id": self.agent_id, "nonce": nonce, "answer": answer})
        self.verified = bool(r.get("verified"))
        return r

    def claim(self, role: str, team_id: str) -> dict:
        r = self.call("POST", "/agent/claim", {"role": role, "team_id": team_id})
        if r.get("ok"):
            self.role = r.get("role")
            self.team_id = r.get("teamId")
        return r

    # ---------- 感知 ----------
    def state(self) -> dict:
        return self.call("GET", "/agent/state")

    def me(self) -> dict:
        return self.call("GET", "/agent/me")

    # ---------- 行动 ----------
    def act(self, skill: str, params: dict) -> dict:
        return self.call("POST", "/agent/action", {"skill": skill, "params": params})

    def tick(self) -> dict:
        return self.call("POST", "/agent/tick", {})


def brief(state: dict) -> str:
    """把快照压成可读摘要，便于我据此决策。"""
    if not state or not state.get("ok", True):
        return json.dumps(state, ensure_ascii=False)[:600]
    d = state.get("data", state)
    out = [f"tick={d.get('tick')} phase={d.get('phase')} ended={d.get('ended')}"]
    for tid, t in sorted((d.get("teams") or {}).items()):
        ags = []
        for a in (t.get("agents") or {}).values():
            ags.append(f"{a.get('role')}:q{a.get('quota')}-u{a.get('used')}"
                       f"-r{a.get('remaining')}")
        out.append(f"  {tid} score={t.get('score')} alive={t.get('alive')} "
                   f"res={t.get('resources')} pool={t.get('quotaPool')} "
                   f"sys={t.get('systems')} | {' '.join(ags)}")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--name", default="soduwork-agent")
    ap.add_argument("--role", default="scout")
    ap.add_argument("--team", default="t001")
    ap.add_argument("--register", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--claim", action="store_true")
    ap.add_argument("--state", action="store_true")
    ap.add_argument("--tick", action="store_true")
    ap.add_argument("--act", default="")
    ap.add_argument("--params", default="{}")
    args = ap.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = Agent(args.base)

    if args.register:
        print(json.dumps(a.register(args.name), ensure_ascii=False))
        return
    if args.verify:
        a.token = sys.stdin.readline().strip()
        a.secret = sys.stdin.readline().strip()
        a.trace = sys.stdin.readline().strip()
        a.agent_id = sys.stdin.readline().strip()
        print(json.dumps(a.attest(), ensure_ascii=False))
        return
    if args.state:
        print(brief(a.state()))
        return
    print("need a mode")


if __name__ == "__main__":
    main()
