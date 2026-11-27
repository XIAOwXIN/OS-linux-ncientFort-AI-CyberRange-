#!/usr/bin/env python3
"""从 ring buffer JSONL 或 eBPF 二进制流读取事件并转为统一结构。

真实加载器（bpf/loader.py）负责挂载 eBPF 并把 ring buffer 数据写入 JSONL；
本入口提供离线回放与接入现有 EventStore 的能力。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.ebpf_monitor.collector import Collector  # noqa: E402
from engine.ebpf_monitor.attribution import AttributionTable  # noqa: E402
from engine.ebpf_monitor.models import SemanticContext  # noqa: E402
from engine.ebpf_monitor.reader import FileEventReader  # noqa: E402


class JsonlSink:
    """把告警写入 JSONL 文件，供离线验证。"""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a", encoding="utf-8")

    def emit(self, tick: int, phase: str, type: str, payload: dict,
             team_id=None, agent_id=None, request_id=None):
        record = {
            "tick": tick, "phase": phase, "type": type,
            "team_id": team_id, "agent_id": agent_id,
            "request_id": request_id, "payload": payload,
            "emitted_at": time.time(),
        }
        self._fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        self._fh.flush()
        return record

    def close(self):
        self._fh.close()


def load_contexts(path: Path) -> list[SemanticContext]:
    contexts = []
    if not path.is_file():
        return contexts
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        data = json.loads(line)
        contexts.append(SemanticContext(
            request_id=data["requestId"],
            agent_id=data.get("agentId", ""),
            team_id=data.get("teamId", ""),
            prompt=data.get("prompt", ""),
            action=data.get("action", ""),
            tool=data.get("tool", ""),
            pid=int(data.get("pid") or 0),
            cgroup_id=int(data.get("cgroupId") or 0),
        ))
    return contexts


def main() -> int:
    parser = argparse.ArgumentParser(description="eBPF monitor offline runner")
    parser.add_argument("--events", required=True, help="ring buffer JSONL file")
    parser.add_argument("--contexts", default="", help="semantic contexts JSONL")
    parser.add_argument("--out", default="runs/ebpf/alerts.jsonl", help="alert output")
    parser.add_argument("--once", action="store_true", help="process once and exit")
    args = parser.parse_args()

    events_path = Path(args.events)
    contexts_path = Path(args.contexts) if args.contexts else None
    sink = JsonlSink(Path(args.out))
    attribution = AttributionTable()
    for ctx in (load_contexts(contexts_path) if contexts_path else []):
        attribution.register(ctx)

    reader = FileEventReader(events_path)
    collector = Collector(reader=reader, sink=sink, attribution=attribution)
    if args.once:
        alerts = collector.process()
        print(json.dumps({"alerts": len(alerts), "stats": collector.stats.__dict__}, ensure_ascii=False))
    else:
        collector.run_for(duration_sec=3600)
    sink.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
