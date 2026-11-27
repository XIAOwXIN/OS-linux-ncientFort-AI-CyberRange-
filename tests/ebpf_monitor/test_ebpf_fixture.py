"""fixture 端到端测试：验证数据完整性与归因准确性。"""

import json
import tempfile
import unittest
from pathlib import Path

from engine.ebpf_monitor import __main__ as cli
from engine.ebpf_monitor.collector import Collector
from engine.ebpf_monitor.models import AnomalyAlert
from engine.ebpf_monitor.reader import FileEventReader

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.contexts = cli.load_contexts(FIXTURES / "contexts.jsonl")
        self.reader = FileEventReader(FIXTURES / "events.jsonl")

    def test_fixture_loads_all_events(self):
        events = self.reader.read()
        self.assertEqual(len(events), 6)
        kinds = {event.kind for event in events}
        self.assertEqual(kinds, {"process", "file", "network"})

    def test_contexts_loaded(self):
        self.assertEqual(len(self.contexts), 2)
        self.assertEqual(self.contexts[0].request_id, "req-a")

    def test_e2e_alert_types_and_attribution(self):
        sink = RecordingSink()
        collector = Collector(reader=self.reader, sink=sink)
        for context in self.contexts:
            collector.register_context(context)

        alerts = collector.process()

        types = sorted(alert.anomaly_type for alert in alerts)
        self.assertEqual(types, [
            "OUT_OF_WORKSPACE_DELETE",
            "SENSITIVE_FILE_ACCESS",
            "UNEXPECTED_SHELL",
        ])

        by_type = {alert.anomaly_type: alert for alert in alerts}
        shell = by_type["UNEXPECTED_SHELL"]
        self.assertEqual(shell.agent_id, "agent-a")
        self.assertEqual(shell.team_id, "t001")
        self.assertEqual(shell.pid, 4100)
        self.assertIn("prompt: locate flag file", shell.cause_chain)
        self.assertIn("execve", shell.cause_chain)
        self.assertIn("/bin/bash", shell.cause_chain)

        delete = by_type["OUT_OF_WORKSPACE_DELETE"]
        self.assertEqual(delete.agent_id, "agent-b")
        self.assertEqual(delete.object_path, "/etc/passwd")

        # 全部告警都应带完整上下文字段
        for alert in alerts:
            payload = alert.to_event_payload()
            for key in ("ts_ns", "pid", "tid", "agent_id", "team_id",
                        "anomaly_type", "evidence", "cause_chain"):
                self.assertIn(key, payload)
            json.loads(alert.to_json())

    def test_unattributed_event_does_not_crash(self):
        sink = RecordingSink()
        collector = Collector(reader=self.reader, sink=sink)
        alerts = collector.process()
        # 没有注册上下文时仍能检测，但 agent_id 为空
        self.assertTrue(all(alert.agent_id == "" for alert in alerts))
        self.assertTrue(len(alerts) >= 2)


class RecordingSink:
    def __init__(self):
        self.events = []

    def emit(self, tick, phase, type, payload, team_id=None, agent_id=None, request_id=None):
        record = {"type": type, "payload": payload, "agent_id": agent_id}
        self.events.append(record)
        return record


if __name__ == "__main__":
    unittest.main()
