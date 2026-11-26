"""命令行入口：

python -m engine.cli run --seed 42 --teams 2 --ticks 10 --out runs/m1
python -m engine.cli verify --run runs/m1
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import config
from .engine import run_match


def cmd_run(args) -> None:
    cfg = config.load(args.config)
    result = run_match(cfg, args.seed, args.teams, args.ticks, args.out)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_verify(args) -> None:
    run_dir = Path(args.run)
    saved = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    cfg = config.load(args.config)
    again = run_match(cfg, saved["seed"], saved["teams"], saved["ticks"], out_dir=None)
    same = again["digest"] == saved["digest"] and again["ranking"] == saved["ranking"]
    print(json.dumps({"same": same, "expected": saved["digest"], "actual": again["digest"]},
                     ensure_ascii=False, indent=2))
    if not same:
        raise SystemExit(1)


def cmd_serve(args) -> None:
    from .webapp import serve
    serve(args.host, args.port)


def main() -> None:
    ap = argparse.ArgumentParser(prog="engine")
    ap.add_argument("--config", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run")
    r.add_argument("--seed", type=int, default=42)
    r.add_argument("--teams", type=int, default=2)
    r.add_argument("--ticks", type=int, default=10)
    r.add_argument("--out", default="runs/m1")
    r.set_defaults(func=cmd_run)

    v = sub.add_parser("verify")
    v.add_argument("--run", required=True)
    v.set_defaults(func=cmd_verify)

    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8123)
    s.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
