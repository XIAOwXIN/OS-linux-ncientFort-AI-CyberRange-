"""接入主流程的集成测试：告警必须落进对局事件流，且不重复消费。"""

import json
import os
import tempfile
import unittest
from pathlib import Path

from engine import agent as agent_mod, config
from engine.ebpf_monitor.integration import (
    EventStoreSink, MatchMonitor, build_monitor, resolve_cgroup_id,
)
from engine.ebpf_monitor.reader import MemoryEventReader, TailFileReader
from engine.events import EventStore

SHELL_EVENT = {
    "ts_ns": 1700000002000000000, "pid": 4100, "tid": 4100, "cpu": 0,
    "kind": 1, "cgroup_id": 7788, "syscall": "execve",
    "object_path": "/bin/bash", "comm": "bash", "ret": 0,
}
SHADOW_EVENT = {
    "ts_ns": 1700000001000000000, "pid": 4100, "tid": 4100, "cpu": 0,
    "kind": 2, "cgroup_id": 7788, "syscall": "openat",
    "object_path": "/etc/shadow", "comm": "agent-a", "ret": 0,
}


class MonitorBridgeTest(unittest.TestCase):
    def setUp(self):
        self.store = EventStore(None)
        self.reader = MemoryEventReader()
        self.monitor = MatchMonitor(self.store, self.reader)

    def test_alert_lands_in_event_store_with_causality(self):
        self.reader.put_raw(SHELL_EVENT)
        self.reader.put_raw(SHADOW_EVENT)
        self.assertTrue(self.monitor.register(
            request_id="req-a", agent_id="agent-a", team_id="t001",
            action="tool_execute", tool="http.get", prompt="locate flag",
            cgroup_id=7788))

        alerts = self.monitor.pump(tick=3)

        self.assertEqual(sorted(a.anomaly_type for a in alerts),
                         ["SENSITIVE_FILE_ACCESS", "UNEXPECTED_SHELL"])
        emitted = [e for e in self.store.events if e.type == "EBPF_ANOMALY"]
        self.assertEqual(len(emitted), 2)
        for event in emitted:
            self.assertEqual(event.phase, "ebpf")
            self.assertEqual(event.tick, 3)
            self.assertEqual(event.agent_id, "agent-a")
            self.assertEqual(event.team_id, "t001")
            self.assertEqual(event.request_id, "req-a")
            self.assertEqual(event.payload["kind"], "anomaly")
            self.assertIn("prompt: locate flag", event.payload["cause_chain"])

    def test_summary_event_is_emitted_once_per_window(self):
        self.reader.put_raw(SHELL_EVENT)
        self.monitor.register(request_id="req-a", agent_id="agent-a",
                              team_id="t001", cgroup_id=7788)
        self.monitor.pump(tick=1)
        summaries = [e for e in self.store.events if e.type == "EBPF_SYSCALL_SUMMARY"]
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0].payload["total_events"], 1)

    def test_pump_does_not_reprocess_events(self):
        self.reader.put_raw(SHELL_EVENT)
        self.monitor.register(request_id="req-a", agent_id="agent-a",
                              team_id="t001", cgroup_id=7788)
        self.assertEqual(len(self.monitor.pump(tick=1)), 1)
        self.assertEqual(self.monitor.pump(tick=2), [])
        self.assertEqual(len([e for e in self.store.events
                              if e.type == "EBPF_ANOMALY"]), 1)

    def test_register_without_kernel_key_is_rejected(self):
        self.assertFalse(self.monitor.register(
            request_id="req-b", agent_id="agent-b", team_id="t002"))

    def test_build_monitor_disabled_without_path(self):
        self.assertIsNone(build_monitor(self.store, ""))
        self.assertIsInstance(build_monitor(self.store, "runs/ebpf/events.jsonl"),
                              MatchMonitor)

    def test_event_store_sink_keeps_payload(self):
        sink = EventStoreSink(self.store)
        sink.emit(tick=1, phase="ebpf", type="EBPF_ANOMALY", payload={"a": 1},
                  team_id="t001", agent_id="agent-a", request_id="req-a")
        self.assertEqual(self.store.events[0].payload, {"a": 1})

    def test_resolve_cgroup_id_without_cgroupfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(resolve_cgroup_id("ctr-1", root=tmp), 0)
        self.assertEqual(resolve_cgroup_id(""), 0)


class TailReaderTest(unittest.TestCase):
    def test_reads_only_complete_new_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text(json.dumps(SHELL_EVENT) + "\n" +
                            json.dumps(SHADOW_EVENT) + "\n" + '{"ts_ns": 1',
                            encoding="utf-8")
            reader = TailFileReader(path)
            self.assertEqual(len(reader.read()), 2)
            self.assertEqual(reader.read(), [])

            with path.open("a", encoding="utf-8") as handle:
                handle.write("0}\n" + json.dumps(SHELL_EVENT) + "\n")
            self.assertEqual(len(reader.read()), 2)


class AgentMatchWiringTest(unittest.TestCase):
    def setUp(self):
        self.env_backup = os.environ.get("YL_EBPF_EVENTS")
        self.tmp = tempfile.TemporaryDirectory()
        self.events_path = Path(self.tmp.name) / "kernel-events.jsonl"
        self.events_path.write_text(json.dumps(SHELL_EVENT) + "\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()
        if self.env_backup is None:
            os.environ.pop("YL_EBPF_EVENTS", None)
        else:
            os.environ["YL_EBPF_EVENTS"] = self.env_backup

    def test_monitor_off_by_default(self):
        os.environ.pop("YL_EBPF_EVENTS", None)
        with tempfile.TemporaryDirectory() as tmp:
            match = agent_mod.AgentMatch(config.load(), 7, 2, Path(tmp))
            try:
                self.assertIsNone(match.ebpf_monitor)
                match.tick()
                self.assertEqual([e for e in match.store.events
                                  if e.phase == "ebpf"], [])
            finally:
                match.close()

    def test_tick_emits_ebpf_events_into_match_store(self):
        os.environ["YL_EBPF_EVENTS"] = str(self.events_path)
        match = agent_mod.AgentMatch(config.load(), 7, 2, Path(self.tmp.name) / "m")
        try:
            self.assertIsNotNone(match.ebpf_monitor)
            self.assertTrue(match.ebpf_monitor.register(
                request_id="req-x", agent_id="agent-x", team_id="t001",
                action="tool_execute", tool="http.get", cgroup_id=7788))

            match.tick()

            anomalies = [e for e in match.store.events if e.type == "EBPF_ANOMALY"]
            self.assertEqual(len(anomalies), 1)
            self.assertEqual(anomalies[0].request_id, "req-x")
            self.assertEqual(anomalies[0].agent_id, "agent-x")
            self.assertEqual(anomalies[0].payload["anomaly_type"], "UNEXPECTED_SHELL")
            # 第二个时辰没有新事件，不得重复告警
            match.tick()
            self.assertEqual(len([e for e in match.store.events
                                  if e.type == "EBPF_ANOMALY"]), 1)
        finally:
            match.close()


if __name__ == "__main__":
    unittest.main()