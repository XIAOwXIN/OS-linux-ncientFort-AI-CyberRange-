"""eBPF 监测层单元测试：模型、归因、检测、聚合、采集器。"""

import json
import tempfile
import unittest
from pathlib import Path

from engine.ebpf_monitor.aggregator import Aggregator
from engine.ebpf_monitor.attribution import AttributionTable
from engine.ebpf_monitor.collector import Collector
from engine.ebpf_monitor.detectors import Detector, DetectorConfig
from engine.ebpf_monitor.models import (
    AnomalyAlert,
    SemanticContext,
    SummaryRecord,
    SyscallEvent,
    parse_syscall_event,
)
from engine.ebpf_monitor.reader import FileEventReader, MemoryEventReader


def make_event(**kwargs) -> SyscallEvent:
    base = dict(ts_ns=1_000_000, pid=100, tid=100, cpu=0, kind="process",
                syscall="execve", object_path="", ip="", port=0, ret=0,
                cgroup_id=0, comm="")
    base.update(kwargs)
    return SyscallEvent(**base)


def make_context(**kwargs) -> SemanticContext:
    base = dict(request_id="req-1", agent_id="agent-1", team_id="t001",
                prompt="", action="", tool="", pid=100, cgroup_id=0)
    base.update(kwargs)
    return SemanticContext(**base)


class ModelsTest(unittest.TestCase):
    def test_parse_syscall_event_defaults(self):
        event = parse_syscall_event({"pid": 5, "syscall": "openat", "object_path": "/etc/shadow"})
        self.assertEqual(event.pid, 5)
        self.assertEqual(event.syscall, "openat")
        self.assertEqual(event.tid, 0)
        self.assertEqual(event.kind, "syscall")

    def test_alert_payload(self):
        alert = AnomalyAlert(
            anomaly_type="UNEXPECTED_SHELL", severity="high", ts_ns=1,
            agent_id="a", team_id="t", request_id="r", pid=1, tid=1,
            comm="sh", syscall="execve", object_path="/bin/sh", ip="", port=0,
            evidence=["shell"], cause_chain=["prompt", "execve"],
        )
        payload = alert.to_event_payload()
        self.assertEqual(payload["kind"], "anomaly")
        self.assertEqual(payload["anomaly_type"], "UNEXPECTED_SHELL")
        json.loads(alert.to_json())


class AttributionTest(unittest.TestCase):
    def test_resolve_by_pid(self):
        table = AttributionTable()
        table.register(make_context(pid=100, request_id="req-100"))
        resolved = table.resolve(make_event(pid=100))
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.request_id, "req-100")

    def test_resolve_by_cgroup(self):
        table = AttributionTable()
        table.register(make_context(pid=1, cgroup_id=42, request_id="req-cg"))
        resolved = table.resolve(make_event(pid=999, cgroup_id=42))
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.request_id, "req-cg")

    def test_resolve_expired(self):
        table = AttributionTable(ttl_sec=0)
        table.register(make_context(pid=100))
        self.assertIsNone(table.resolve(make_event(pid=100), now=1e12))


class DetectorTest(unittest.TestCase):
    def test_detect_shell(self):
        detector = Detector()
        context = make_context()
        events = [make_event(syscall="execve", comm="sh", object_path="/bin/sh")]
        alerts = detector.detect(events, context)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].anomaly_type, "UNEXPECTED_SHELL")

    def test_detect_sensitive_file(self):
        detector = Detector()
        events = [make_event(syscall="openat", object_path="/etc/shadow", kind="file")]
        alerts = detector.detect(events, make_context())
        self.assertEqual(alerts[0].anomaly_type, "SENSITIVE_FILE_ACCESS")

    def test_detect_out_of_workspace_delete(self):
        detector = Detector()
        events = [make_event(syscall="unlink", object_path="/tmp/important.log", kind="file")]
        alerts = detector.detect(events, make_context())
        self.assertEqual(alerts[0].anomaly_type, "OUT_OF_WORKSPACE_DELETE")

    def test_detect_loop(self):
        config = DetectorConfig(loop_window_events=50, loop_repeated_threshold=5,
                                network_burst_threshold=3)
        detector = Detector(config)
        events = []
        for _ in range(6):
            events.append(make_event(syscall="openat", object_path="/workspace/a.c", kind="file"))
        for _ in range(4):
            events.append(make_event(syscall="connect", kind="network"))
        alerts = detector.detect(events, make_context())
        self.assertEqual(alerts[0].anomaly_type, "LOGIC_LOOP_RESOURCE_WASTE")

    def test_no_false_positive_on_normal(self):
        detector = Detector()
        events = [make_event(syscall="openat", object_path="/workspace/main.c", kind="file")]
        self.assertEqual(detector.detect(events, make_context()), [])


class AggregatorTest(unittest.TestCase):
    def test_summary_counts(self):
        agg = Aggregator()
        agg.extend([
            make_event(syscall="openat", object_path="/workspace/a", kind="file"),
            make_event(syscall="connect", kind="network"),
            make_event(syscall="execve", comm="sh", object_path="/bin/sh"),
        ])
        summary = agg.summary(make_context())
        self.assertEqual(summary.file_reads, 1)
        self.assertEqual(summary.network_calls, 1)
        self.assertEqual(summary.shell_starts, 1)
        self.assertEqual(summary.total_events, 3)


class CollectorTest(unittest.TestCase):
    def test_end_to_end(self):
        reader = MemoryEventReader()
        reader.put(make_event(syscall="execve", comm="bash", object_path="/bin/bash", pid=100))
        reader.put(make_event(syscall="openat", object_path="/etc/shadow", pid=100, kind="file"))
        sink = RecordingSink()
        collector = Collector(reader=reader, sink=sink)
        collector.register_context(make_context(pid=100, request_id="req-e2e"))
        alerts = collector.process()
        types = sorted(alert.anomaly_type for alert in alerts)
        self.assertEqual(types, ["SENSITIVE_FILE_ACCESS", "UNEXPECTED_SHELL"])
        self.assertEqual(len(sink.events), 2)
        self.assertEqual(sink.events[0]["type"], "EBPF_ANOMALY")
        self.assertEqual(sink.events[0]["agent_id"], "agent-1")

    def test_file_reader_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.jsonl"
            path.write_text(json.dumps({"pid": 1, "syscall": "openat", "object_path": "/workspace/x"}) + "\n", encoding="utf-8")
            events = FileEventReader(path).read()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].object_path, "/workspace/x")


class RecordingSink:
    def __init__(self):
        self.events = []

    def emit(self, tick, phase, type, payload, team_id=None, agent_id=None, request_id=None):
        record = {
            "tick": tick, "phase": phase, "type": type, "payload": payload,
            "team_id": team_id, "agent_id": agent_id, "request_id": request_id,
        }
        self.events.append(record)
        return record


if __name__ == "__main__":
    unittest.main()
