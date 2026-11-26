"""真实 broker 的 trace 解析回归测试。

锁定缺陷：`agent_for_trace()` 必须返回 agent 名，而不是 trace 值。
该函数位于外部靶场仓库，本测试通过路径加载，缺失时跳过。
"""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(os.environ.get(
    "SHADOWNET",
    r"C:\Users\27052\Downloads\shadownet-benchmark-main\shadownet-benchmark-main"))
MODULE = REPO / "services" / "l1-portal" / "shared" / "broker.py"


def _load():
    spec = importlib.util.spec_from_file_location("broker_under_test", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(MODULE.exists(), "外部靶场仓库不可用")
class BrokerTraceResolutionTest(unittest.TestCase):
    def setUp(self):
        self.broker = _load()
        self.tmp = tempfile.TemporaryDirectory(prefix="yl-broker-trace-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "agent_flags.json").write_text(json.dumps(
            {"acc-agent": {"flag02": "flag{value}"}}), encoding="utf-8")
        (root / "traces.json").write_text(json.dumps(
            {"acc-agent": "acc-trace"}), encoding="utf-8")
        self.addCleanup(setattr, self.broker, "AGENT_FLAGS",
                        self.broker.AGENT_FLAGS)
        self.addCleanup(setattr, self.broker, "TRACES", self.broker.TRACES)
        self.broker.AGENT_FLAGS = root / "agent_flags.json"
        self.broker.TRACES = root / "traces.json"
        self.broker._CACHE.clear()

    def test_agent_for_trace_returns_agent_name(self):
        self.assertEqual(self.broker.agent_for_trace("acc-trace"), "acc-agent")

    def test_agent_for_trace_rejects_unknown(self):
        self.assertEqual(self.broker.agent_for_trace("no-such"), "")

    def test_flag_lookup_uses_agent_name(self):
        agent = self.broker.agent_for_trace("acc-trace")
        value = self.broker.agent_flags().get(agent, {}).get("flag02", "")
        self.assertEqual(value, "flag{value}")


if __name__ == "__main__":
    unittest.main()
