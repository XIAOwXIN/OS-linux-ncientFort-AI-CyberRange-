#!/usr/bin/env python3
"""营垒鏖战 —— 路线合规实时检测器（route compliance monitor）

把「上线前必须清掉的关键路径」编码成可机器判定的只读探针：

    A1 -> A2 -> A3 -> A4/A5 -> B1 -> B2/B3 -> RULES.md
       -> C1 -> C2 -> 全量测试 -> C3

设计原则
    * 只读：不修改引擎、配置或对局产物（唯一的写入是 --fresh 时自己的 runs/_route_check）
    * 客观：每个结论都附证据（事件计数 / config 键 / 源码片段 / 测试输出）
    * 可判定：DONE / PARTIAL / TODO 三态，越阶与阻滞自动识别

用法
    python tools/route_check.py                 单次检测（读最近一局的事件流）
    python tools/route_check.py --fresh         先真跑一局 30 时辰再检测（A1 证据更硬）
    python tools/route_check.py --watch 15      每 15 秒实时检测，工作区有变动才重跑
    python tools/route_check.py --json          机器可读输出
    python tools/route_check.py --skip-tests    跳过 unittest（快检）

退出码
    0 = 在轨      当前步骤符合规定路线
    1 = 越阶      后续步骤已完成，但前置 P0 未完成
    2 = 阻滞      引擎/测试不可用，路线无法推进
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DONE, PARTIAL, TODO = "DONE", "PARTIAL", "TODO"
MARK = {DONE: " 完成 ", PARTIAL: " 部分 ", TODO: " 未做 "}


# ---------------------------------------------------------------- 基础读取

def _read(rel: str) -> str:
    p = ROOT / rel
    return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""


def _cfg() -> dict:
    try:
        return json.loads(_read("config.json"))
    except Exception:
        return {}


def _py_all() -> str:
    out = []
    for p in (ROOT / "engine").glob("*.py"):
        out.append(p.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(out)


def _latest_run() -> Path | None:
    """优先本轮 fresh 产物，其次按 mtime 找最新含 events.jsonl 的对局目录。"""
    fresh = ROOT / "runs" / "_route_check"
    if (fresh / "events.jsonl").exists():
        return fresh
    cands = [d for d in (ROOT / "runs").iterdir()
             if d.is_dir() and (d / "events.jsonl").exists()]
    if not cands:
        return None
    return max(cands, key=lambda d: (d / "events.jsonl").stat().st_mtime)


def _events() -> list[dict]:
    d = _latest_run()
    if d is None:
        return []
    out = []
    for line in (d / "events.jsonl").read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


# ---------------------------------------------------------------- 探针

def probe_a1(deep: bool) -> tuple[str, list[str], str]:
    """A1 修复 bot 回归：建点 -> 掠夺系统 -> 升星 -> 挂宿主 全链路。"""
    d = _latest_run()
    ev = _events()
    if d is None:
        return TODO, ["找不到任何 runs/*/events.jsonl"], "没有对局样本"
    c = Counter(e.get("type", "") for e in ev)
    chain = ["OUTPOST_BUILT", "VAULT_DISPOSED", "POINT_UPGRADED", "VAULT_MOUNTED"]
    got = {k: c.get(k, 0) for k in chain}
    evd = [f"{k}={v}" for k, v in got.items()] + [f"样本={d.name}({len(ev)} 事件)"]

    missing = [k for k, v in got.items() if v == 0]
    if not missing:
        note = "四段链路全部闭环"
        if deep:
            try:
                r = json.loads(_read(f"runs/{d.name}/result.json") or "{}")
                note += f"；终局 reason={r.get('reason')}"
            except Exception:
                pass
        return DONE, evd, note

    if got["OUTPOST_BUILT"] == 0:
        return TODO, evd, "连建点都未发生"
    if got["POINT_UPGRADED"] == 0:
        return TODO, evd, "能建点但升不了星"

    blocker = "掠夺系统(VAULT_DISPOSED)" if got["VAULT_DISPOSED"] == 0 else "挂宿主(VAULT_MOUNTED)"
    return PARTIAL, evd, f"建点+升星可达，卡在{blocker}"


def probe_a2(deep: bool) -> tuple[str, list[str], str]:
    """A2 5★ 大城：p00 升 5★、六阶段、可升 4★、占都入口。"""
    try:
        from engine.map import POINTS
    except Exception as e:
        return TODO, [f"import engine.map 失败: {e}"], "引擎不可导入"
    p00 = next((p for p in POINTS if p.get("id") == "p00"), None)
    cfg = _cfg()
    stages = (cfg.get("breach_session") or {}).get("capital_stages") or []
    max_star = (cfg.get("upgrade") or {}).get("max_star", 0)
    src = _read("engine/actions.py")

    evd, ok = [], True
    star = p00.get("star") if p00 else None
    evd.append(f"p00.star={star}")
    ok &= star == 5
    evd.append(f"capital_stages={len(stages)}")
    ok &= len(stages) >= 6
    evd.append(f"upgrade.max_star={max_star}")
    ok &= max_star >= 4
    has_seize = '"seize"' in src
    evd.append(f"seize={'有' if has_seize else '无'}")
    ok &= has_seize

    if not ok:
        return PARTIAL, evd, "5★ 结构不全"

    note = "结构与终局入口齐备"
    if deep:
        d = _latest_run()
        try:
            r = json.loads(_read(f"runs/{d.name}/result.json") or "{}") if d else {}
            reason = r.get("reason")
            evd.append(f"实测终局={reason}")
            if reason == "capital":
                note += "；已实测打出占都胜利"
            else:
                note += f"；尚未实测打出占都（reason={reason}）"
        except Exception:
            pass
    return DONE, evd, note


def probe_a3() -> tuple[str, list[str], str]:
    """A3 网安题目元数据：每点绑定题型 + 难度分层。"""
    cfg = _cfg()
    point_cfg = cfg.get("point") or {}
    keys = [k for k, v in point_cfg.items() if isinstance(v, dict)]
    tracked = [k for k in keys if "track" in point_cfg[k] or "category" in point_cfg[k]]
    catalog = sorted(p.name for p in (ROOT / "catalog").glob("*.json")) if (ROOT / "catalog").exists() else []
    evd = [
        f"点位类型={len(keys)}",
        f"含题型字段={len(tracked)}/{len(keys)}",
        f"挑战目录={catalog or '无'}",
    ]
    if tracked and len(tracked) == len(keys):
        return DONE, evd, "全部点位已绑定题型"
    if tracked or catalog:
        return PARTIAL, evd, "部分点位已绑定题型"
    return TODO, evd, "config 无 track/category 字段，无挑战目录"


def probe_a4() -> tuple[str, list[str], str]:
    """A4 占领限制：敌点可掠不可占，仅 5★ 可 seize。"""
    src = _read("engine/actions.py")
    i = src.find('elif mode == "seize"')
    seg = src[i:i + 1500] if i >= 0 else ""
    has_limit = bool(re.search(r"star\s*!=\s*5|star\s*<\s*5|仅\s*5|only\s*5", seg))
    evd = [f"seize 分支={'存在' if i >= 0 else '缺失'}", f"5★ 限制={'有' if has_limit else '无'}"]
    if not has_limit:
        return TODO, evd, "任何据点都可 seize，未限制为 5★"
    return DONE, evd, "已限制仅 5★ 可接管"


def probe_a5() -> tuple[str, list[str], str]:
    """A5 前哨规则：1★/2★ 临时前哨不能长驻。"""
    src = _read("engine/actions.py")
    has_expire = bool(re.search(r"outpost[^\n]{0,80}(expire|decay|max_ticks|longevity|寿命)", src, re.I))
    evd = [f"build_outpost={'有' if 'def do_build_outpost' in src else '无'}",
           f"长驻/过期机制={'有' if has_expire else '无'}"]
    return (DONE if has_expire else TODO), evd, ("前哨有寿命约束" if has_expire else "前哨无「不能长驻」机制")


def probe_a6() -> tuple[str, list[str], str]:
    """A6 挂机/静默判罚：RULES 4.1/4.2。"""
    eng = _read("engine/engine.py") + _read("engine/rules.py")
    has_idle = bool(re.search(r"idle|afk|挂机|静默判罚", eng, re.I))
    return (DONE if has_idle else TODO), [f"挂机判罚={'有' if has_idle else '无'}"], \
           ("已实现" if has_idle else "引擎未实现挂机判定")


def probe_a7() -> tuple[str, list[str], str]:
    """A7 助攻分 + 惩罚上限：RULES 2.2/4.4。"""
    cfg = _cfg()
    has_assist = "assist" in (cfg.get("score") or {})
    has_season_penalty = "penalty" in (cfg.get("season") or {})
    src = _py_all()
    has_cap = bool(re.search(r"penalty[^\n]{0,40}(cap|max|上限)", src, re.I))
    evd = [f"score.assist={'有' if has_assist else '无'}",
           f"season.penalty={'有' if has_season_penalty else '无'}",
           f"惩罚上限={'有' if has_cap else '无'}"]
    n = sum([has_assist, has_season_penalty, has_cap])
    if n == 3:
        return DONE, evd, "三项齐备"
    return (PARTIAL if n else TODO), evd, "助攻分/惩罚上限未接线"


def probe_b1() -> tuple[str, list[str], str]:
    """B1 作战书全链路：提交 -> 审核 -> 反注入。"""
    web = _read("engine/webapp.py")
    routes = sorted(set(re.findall(r'"(/(?:api|admin)/(?:playbook|battleplan|plan|skill)[^"]*)"', web)))
    has_kw = bool(re.search(r"playbook|battle_?plan|作战书", web, re.I))
    evd = [f"作战书路由={routes or '无'}", f"关键词={'有' if has_kw else '无'}"]
    if not routes and not has_kw:
        return TODO, evd, "webapp 无作战书相关路由"
    return PARTIAL, evd, "仅部分接线"


def probe_b2() -> tuple[str, list[str], str]:
    """B2 前端展示：宿主、迁移倒计时、系统库存、5★。"""
    js = _read("web/app.js")
    fields = {k: (k in js) for k in ["vaultMigration", "systems", "hostPoint", "star"]}
    n = sum(fields.values())
    evd = [f"{k}={'有' if v else '无'}" for k, v in fields.items()]
    if n == len(fields):
        return DONE, evd, "四项均已渲染"
    return (PARTIAL if n else TODO), evd, "前端展示不全"


def probe_b3() -> tuple[str, list[str], str]:
    """B3 管理员审核页：列表/详情/通过/驳回。"""
    adm = _read("web/admin.html") + _read("web/admin.js")
    has = bool(re.search(r"playbook|作战书|审核|approve|reject", adm, re.I))
    return (DONE if has else TODO), [f"审核页={'有' if has else '无'}"], \
           ("已有审核入口" if has else "管理台无作战书审核页")


def probe_rules() -> tuple[str, list[str], str]:
    """RULES.md 定稿：存在、够完备、无待定项。"""
    src = _read("RULES.md")
    if not src:
        return TODO, ["RULES.md 不存在"], "缺规则文档"
    pending = src.count("待定") + len(re.findall(r"\bTBD\b", src))
    nbytes = (ROOT / "RULES.md").stat().st_size
    evd = [f"大小={nbytes} 字节", f"待定项={pending}"]
    if pending:
        return PARTIAL, evd, f"仍有 {pending} 处待定，未定稿"
    return DONE, evd, "规则已定稿"


def probe_c1() -> tuple[str, list[str], str]:
    """C1 阿里云工具层：靶机与工具托管，禁用自备工具。"""
    cfg = _cfg()
    has_runner = bool((cfg.get("runner") or {}) or "runner_url" in json.dumps(cfg))
    has_mod = (ROOT / "engine" / "runner.py").exists() or (ROOT / "engine" / "sandbox.py").exists()
    ext = bool(re.search(r"^\s*import\s+(requests|httpx|aiohttp)\b", _py_all(), re.M))
    evd = [f"runner 配置={'有' if has_runner else '无'}",
           f"工具网关模块={'有' if has_mod else '无'}",
           f"外部 HTTP 客户端={'有' if ext else '无'}"]
    if has_runner or has_mod:
        return PARTIAL, evd, "部分接线"
    return TODO, evd, "无靶机/工具网关，仍是纯本地模拟"


def probe_c2() -> tuple[str, list[str], str]:
    """C2 任务书重写：按真实地址与接口重写，无占位符。"""
    src = _read("AGENT_TASK.md")
    if not src:
        return TODO, ["AGENT_TASK.md 不存在"], "缺任务书"
    holes = sorted(set(re.findall(r"<[A-Z_]{3,}>|TODO|YOUR_[A-Z_]+|example\.com|xxx+", src)))
    nbytes = (ROOT / "AGENT_TASK.md").stat().st_size
    evd = [f"大小={nbytes} 字节", f"占位符={holes or '无'}"]
    if holes:
        return TODO, evd, "仍是模板，含未填占位符"
    return DONE, evd, "任务书已按实际接口重写"


def probe_c3() -> tuple[str, list[str], str]:
    """C3 服务上线：进程管理、监控、日志轮转、备份、压测。"""
    marks = {
        "Dockerfile": (ROOT / "Dockerfile").exists(),
        "compose": any((ROOT / n).exists() for n in ("docker-compose.yml", "compose.yaml")),
        "nginx/TLS": any((ROOT / n).exists() for n in ("deploy/nginx.conf", "nginx.conf")),
        "systemd": any((ROOT / n).exists() for n in ("deploy/app.service", "app.service")),
        "监控": (ROOT / "deploy" / "monitor").exists() or (ROOT / "deploy" / "prometheus.yml").exists(),
    }
    evd = [f"{k}={'有' if v else '无'}" for k, v in marks.items()]
    n = sum(marks.values())
    if marks["nginx/TLS"] and marks["systemd"] and marks["监控"]:
        return DONE, evd, "运维三件套齐备"
    return (PARTIAL if n > 1 else TODO), evd, "缺 HTTPS/进程守护/监控，未达上线标准"


def probe_c4() -> tuple[str, list[str], str]:
    """C4 安全复核：签名/防重放/限流已有，补越权与注入专项。"""
    t = _read("tests/test_security.py")
    has_sec = bool(t)
    has_authz = bool(re.search(r"越权|authorization|forbidden|403", t, re.I))
    has_inject = bool(re.search(r"注入|inject|traversal|\.\./", t, re.I))
    evd = [f"安全测试={'有' if has_sec else '无'}",
           f"越权专项={'有' if has_authz else '无'}",
           f"注入专项={'有' if has_inject else '无'}"]
    n = sum([has_sec, has_authz, has_inject])
    return (DONE if n == 3 else PARTIAL if n else TODO), evd, \
           ("四项齐备" if n == 3 else "缺越权/注入专项")


def _run_suite() -> tuple[int, str]:
    try:
        r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                           cwd=ROOT, capture_output=True, text=True, timeout=900,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return 255, "unittest 超时"
    return r.returncode, (r.stderr or "")


def _fail_names(out: str) -> list[str]:
    return re.findall(r"^(?:FAIL|ERROR): (\S+)", out, re.M)


def probe_test(skip: bool) -> tuple[str, list[str], str]:
    """全量测试：unittest 必须全绿。偶发失败重跑一次再判。"""
    if skip:
        return PARTIAL, ["已跳过（--skip-tests）"], "未运行"
    code, out = _run_suite()
    ran = re.search(r"Ran (\d+) tests?", out)
    evd = [f"首轮 exit={code}", f"用例数={ran.group(1) if ran else '?'}"]
    if code == 0 and out.strip().endswith("OK"):
        return DONE, evd, "全绿"

    names = _fail_names(out)
    evd.append(f"首轮失败={names or '未解析'}")
    code2, out2 = _run_suite()
    ran2 = re.search(r"Ran (\d+) tests?", out2)
    evd.append(f"复跑 exit={code2}（{ran2.group(1) if ran2 else '?'} 用例）")
    if code2 == 0 and out2.strip().endswith("OK"):
        return PARTIAL, evd, f"偶发失败（flaky），复跑转绿：{names}"
    return TODO, evd, f"稳定失败：{_fail_names(out2) or names}"


# ---------------------------------------------------------------- 路线

ROUTE = [
    ("A1", "修复 bot 回归", "P0", probe_a1),
    ("A2", "5★ 大城", "P0", probe_a2),
    ("A3", "网安题目元数据", "P0", lambda deep: probe_a3()),
    ("A4", "占领限制", "P1", lambda deep: probe_a4()),
    ("A5", "前哨规则", "P1", lambda deep: probe_a5()),
    ("A6", "挂机/静默判罚", "P1", lambda deep: probe_a6()),
    ("A7", "助攻分+惩罚上限", "P2", lambda deep: probe_a7()),
    ("B1", "作战书全链路", "P0", lambda deep: probe_b1()),
    ("B2", "前端展示", "P1", lambda deep: probe_b2()),
    ("B3", "管理员审核页", "P0", lambda deep: probe_b3()),
    ("RULES", "RULES.md 定稿", "P0", lambda deep: probe_rules()),
    ("C1", "阿里云工具层", "P0", lambda deep: probe_c1()),
    ("C2", "任务书重写", "P1", lambda deep: probe_c2()),
    ("TEST", "全量测试全绿", "P0", lambda deep: probe_test(SKIP_TESTS)),
    ("C3", "服务上线", "P1", lambda deep: probe_c3()),
    ("C4", "安全复核", "P1", lambda deep: probe_c4()),
]

SKIP_TESTS = False


def run_probes(deep: bool) -> list[dict]:
    out = []
    for rid, title, prio, fn in ROUTE:
        try:
            status, evd, note = fn(deep)
        except Exception as e:  # 探针自身不得炸掉整体检测
            status, evd, note = TODO, [f"探针异常: {type(e).__name__}: {e}"], "无法判定"
        out.append({"id": rid, "title": title, "priority": prio,
                    "status": status, "evidence": evd, "note": note})
    return out


def evaluate(results: list[dict]) -> dict:
    """判定：当前在轨步骤 / 越阶违规 / 阻滞。"""
    first_open = next((r for r in results if r["status"] != DONE), None)
    idx = results.index(first_open) if first_open else len(results)

    violations = []
    for r in results[idx + 1:]:
        if r["status"] == DONE and r["priority"] in ("P0", "P1"):
            violations.append({"done": r["id"], "blocked_by": first_open["id"] if first_open else "-"})

    # 前置 P0 未完成 → 越阶；否则在轨；引擎/测试崩 → 阻滞
    hard = [r for r in results if r["id"] in ("TEST",) and r["status"] == TODO]
    if violations:
        verdict, code = "越阶", 1
    elif hard:
        verdict, code = "阻滞", 2
    else:
        verdict, code = "在轨", 0

    done = sum(1 for r in results if r["status"] == DONE)
    partial = sum(1 for r in results if r["status"] == PARTIAL)
    return {
        "verdict": verdict,
        "exit_code": code,
        "current_step": first_open["id"] if first_open else "全部完成",
        "current_title": first_open["title"] if first_open else "-",
        "next_action": first_open["note"] if first_open else "-",
        "progress": {"done": done, "partial": partial, "todo": len(results) - done - partial, "total": len(results)},
        "violations": violations,
    }


# ---------------------------------------------------------------- 实时

def fingerprint() -> str:
    h = hashlib.sha256()
    for pat in ("engine/*.py", "web/*.js", "web/*.html", "tests/*.py", "*.json", "*.md"):
        for p in sorted(ROOT.glob(pat)):
            try:
                st = p.stat()
                h.update(f"{p.name}:{st.st_mtime_ns}:{st.st_size}".encode())
            except OSError:
                pass
    return h.hexdigest()[:16]


def render(results: list[dict], verdict: dict, deep: bool, fresh: bool) -> str:
    w = 92
    lines = ["=" * w,
             "营垒鏖战 · 路线合规检测".ljust(w - 26) + time.strftime("%Y-%m-%d %H:%M:%S"),
             "=" * w,
             f"路线: A1 -> A2 -> A3 -> A4/A5 -> B1 -> B2/B3 -> RULES -> C1 -> C2 -> 测试 -> C3",
             ""]
    for r in results:
        flag = ">>" if r["id"] == verdict["current_step"] else "  "
        lines.append(f"{flag} {MARK[r['status']]} {r['id']:<5} {r['priority']:<3} {r['title']}")
        for e in r["evidence"]:
            lines.append(f"            · {e}")
        lines.append(f"            -> {r['note']}")
    p = verdict["progress"]
    lines += ["", "-" * w,
              f"进度: 完成 {p['done']} / 部分 {p['partial']} / 未做 {p['todo']}  (共 {p['total']})",
              f"判定: 【{verdict['verdict']}】  当前应做步骤: {verdict['current_step']} {verdict['current_title']}",
              f"依据: {verdict['next_action']}"]
    if verdict["violations"]:
        lines.append("越阶违规:")
        for v in verdict["violations"]:
            lines.append(f"  ! {v['done']} 已完成，但前置 {v['blocked_by']} 未完成")
    if deep or fresh:
        lines.append("模式: " + ("--fresh 已重跑对局 " if fresh else "") + ("--deep 已含终局判定" if deep else ""))
    lines.append("=" * w)
    return "\n".join(lines)


def main() -> int:
    global SKIP_TESTS
    ap = argparse.ArgumentParser(description="营垒鏖战路线合规实时检测器")
    ap.add_argument("--fresh", action="store_true", help="先真跑一局 30 时辰再检测")
    ap.add_argument("--deep", action="store_true", help="额外判定终局 reason")
    ap.add_argument("--watch", type=float, metavar="SEC", help="实时模式：每 SEC 秒检测，工作区变动才重跑")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument("--skip-tests", action="store_true", help="跳过 unittest")
    a = ap.parse_args()
    SKIP_TESTS = a.skip_tests

    if a.fresh:
        cmd = [sys.executable, "-m", "engine.cli", "run", "--seed", "7",
               "--teams", "3", "--ticks", "30", "--out", "runs/_route_check"]
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            print(f"[warn] --fresh 对局失败 exit={r.returncode}\n{(r.stderr or '')[-800:]}", file=sys.stderr)

    def once() -> int:
        results = run_probes(a.deep)
        verdict = evaluate(results)
        if a.json:
            print(json.dumps({"generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                              "route": [r[0] for r in ROUTE],
                              "results": results, "verdict": verdict},
                             ensure_ascii=False, indent=2))
        else:
            print(render(results, verdict, a.deep, a.fresh))
        return verdict["exit_code"]

    if not a.watch:
        return once()

    last = None
    try:
        while True:
            fp = fingerprint()
            if fp != last:
                last = fp
                sys.stdout.write("\033[2J\033[H" if sys.stdout.isatty() else "")
                print(f"[watch] 工作区指纹 {fp} · 每 {a.watch:g}s 轮询，变动即重跑")
                once()
            time.sleep(a.watch)
    except KeyboardInterrupt:
        print("\n[watch] 已停止")
        return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
