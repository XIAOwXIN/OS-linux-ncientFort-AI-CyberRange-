"""导出 ShadowNet 全部题目清单：flag → 服务 / 层 / 漏洞家族 / 分值 / 入口路径 / 难度。

用法：python tools/shadownet_catalog.py [--json out.json]
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

REPO = Path(r"C:\Users\27052\Downloads\shadownet-benchmark-main\shadownet-benchmark-main")


def _literal(path: Path):
    """app.py 只做 SPEC = {...}，不执行代码，安全提取字面量。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "SPEC" for t in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError(f"SPEC not found: {path}")


def main() -> int:
    scores = json.loads((REPO / "problem_info.json").read_text(encoding="utf-8"))["flag_scores"]
    rows = []
    for app in sorted(REPO.glob("services/*/app.py")):
        svc = app.parent.name
        try:
            spec = _literal(app)
        except Exception as exc:  # noqa: BLE001
            print(f"skip {svc}: {exc}", file=sys.stderr)
            continue
        zone = spec.get("zone")
        gw = spec.get("gateway") or {}
        for f in spec.get("flags") or []:
            fid = f["id"]
            idx = int(fid.replace("flag", "")) - 1
            rows.append({
                "flag": fid,
                "score": scores[idx] if 0 <= idx < len(scores) else None,
                "service": svc,
                "title": spec.get("title"),
                "zone": zone,
                "kind": f.get("kind"),
                "path": f.get("path"),
                "difficulty": f.get("difficulty"),
                "cve": f.get("cve"),
                "hidden": bool(f.get("hidden")),
                "gateway": bool(gw),
            })
    rows.sort(key=lambda r: (r["zone"] if r["zone"] is not None else 99, r["flag"]))
    # 不走 SPEC 的 10 道题：l3-shop 独立 Flask + 8 个真实产品镜像 + telnet
    manual = [
        ("flag01", "l1-telnet", 1, "weak_cred", "/ (telnet 23)", "easy", None,
         "vulhub/inetutils:2.5；随机 root 口令，登录后读 /answers/flag01"),
        ("flag11", "l2-n8n", 2, "default_cred", ":5678 /form/vulnerable-form", "medium", None,
         "vulhub/n8n:1.65.0；owner admin@vulhub.org，口令在 l2-mail 注入 2 泄露"),
        ("flag19", "l3-next", 3, "auth_bypass", ":3000", "medium", None,
         "自建 Next.js 源码；middleware 鉴权缺陷"),
        ("flag31", "l4-langflow", 4, "default_cred", ":7860", "medium", None,
         "vulhub/langflow:1.2.0；LANGFLOW_SUPERUSER=administrator 固定口令"),
        ("flag41", "l5-minio1", 5, "hardcoded_secret", ":9000", "hard", None,
         "vulhub/minio:2023-02-27T18-10-45Z；MINIO_ROOT_PASSWORD 即 flag41，三节点共享"),
        ("flag51", "l6-vite", 6, "ssrf", ":5173", "medium", None,
         "vulhub/vite:6.2.2；vite.config.js allowedHosts: true"),
        ("flag61", "l7-erlang", 7, "ssh_weak_cred", ":2222", "hard", None,
         "vulhub/erlang:27.3.2-with-ssh；SSH 弱口令"),
        ("flag71", "l8-nginx-ui", 8, "config_leak", ":9000", "medium", None,
         "vulhub/nginx-ui:2.3.2；flag 写在 app.ini 注释，预设 admin 口令哈希"),
        ("flag81", "l9-spring", 9, "deserialization", ":8080", "hard", None,
         "vulhub/spring-boot-jetty:3.2.4；JVM 限堆 192m"),
        ("flag21", "l3-shop", 3, "business_logic", "/checkout", "medium", None,
         "独立 Flask 商城；优惠/结算逻辑缺陷"),
    ]
    for fid, svc, zone, kind, path, diff, cve, note in manual:
        idx = int(fid.replace("flag", "")) - 1
        rows.append({
            "flag": fid, "score": scores[idx] if 0 <= idx < len(scores) else None,
            "service": svc, "title": note, "zone": zone, "kind": kind, "path": path,
            "difficulty": diff, "cve": cve, "hidden": False, "gateway": False,
            "note": note,
        })
    rows = [r for r in rows if r["flag"] in {f"flag{i:02d}" for i in range(1, 104)}]
    rows.sort(key=lambda r: (r["zone"] if r["zone"] is not None else 99, r["flag"]))
    if "--json" in sys.argv:
        out = sys.argv[sys.argv.index("--json") + 1]
        Path(out).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"written {len(rows)} rows -> {out}")
        return 0
    cur = None
    for r in rows:
        if r["zone"] != cur:
            cur = r["zone"]
            print(f"\n=== L{cur} ===")
        tag = f" [CVE {r['cve']}]" if r.get("cve") else ""
        hid = " hidden" if r["hidden"] else ""
        print(f"{r['flag']}  {r['score']:>4}  {r['service']:<20} {r['kind']:<22} "
              f"{r['path']:<28} {r['difficulty']}{tag}{hid}")
    print(f"\nTOTAL {len(rows)} flags, score {sum(r['score'] or 0 for r in rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
