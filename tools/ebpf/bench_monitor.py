#!/usr/bin/env python3
"""eBPF 监测层用户态性能评估。

生成合成事件流，测量解析、归因、检测、上报的吞吐与延迟。
注意：合成数据仅用于评估用户态处理开销，不冒充真实内核采集数据。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.ebpf_monitor.collector import Collector  # noqa: E402
from engine.ebpf_monitor.attribution import AttributionTable  # noqa: E402
from engine.ebpf_monitor.models import SemanticContext  # noqa: E402
from engine.ebpf_monitor.reader import MemoryEventReader  # noqa: E402


class CountingSink:
    def __init__(self):
        self.count = 0

    def emit(self, *args, **kwargs):
        self.count += 1
        return None


def build_events(count: int):
    events = []
    for i in range(count):
        if i % 10 == 0:
            events.append({"pid": 100 + (i % 4), "syscall": "execve",
                           "comm": "sh", "object_path": "/bin/sh", "kind": "process"})
        elif i % 10 == 1:
            events.append({"pid": 100 + (i % 4), "syscall": "openat",
                           "object_path": "/etc/shadow", "kind": "file"})
        elif i % 10 == 2:
            events.append({"pid": 100 + (i % 4), "syscall": "connect",
                           "ip": "1.1.1.1", "port": 443, "kind": "network"})
        else:
            events.append({"pid": 100 + (i % 4), "syscall": "openat",
                           "object_path": "/workspace/main.c", "kind": "file"})
    return events


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=100000)
    parser.add_argument("--batch", type=int, default=1000)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    attribution = AttributionTable()
    for i in range(4):
        attribution.register(SemanticContext(
            request_id=f"req-{i}", agent_id=f"agent-{i}", team_id="t001",
            pid=100 + i, cgroup_id=0,
        ))

    events = build_events(args.events)
    sink = CountingSink()
    latencies = []
    processed = 0
    alerts = 0
    start_all = time.perf_counter()

    for _ in range(args.rounds):
        reader = MemoryEventReader()
        for event in events:
            reader.put_raw(event)
        collector = Collector(reader=reader, sink=sink, attribution=attribution)
        start = time.perf_counter()
        produced = collector.process()
        alerts += len(produced)
        processed += len(events)
        latencies.append(time.perf_counter() - start)

    total_sec = time.perf_counter() - start_all
    per_round = latencies[0] if latencies else 0.0
    throughput = processed / total_sec if total_sec > 0 else 0.0
    result = {
        "eventsPerRound": args.events,
        "rounds": args.rounds,
        "totalProcessed": processed,
        "alerts": alerts,
        "totalSeconds": round(total_sec, 4),
        "firstRoundSeconds": round(per_round, 4),
        "eventsPerSecond": round(throughput),
        "medianRoundSeconds": round(statistics.median(latencies), 4) if latencies else 0,
        "note": "synthetic userspace benchmark, not kernel overhead",
    }
    print(json.dumps(result, ensure_ascii=False, indent=2) if not args.json
          else json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
