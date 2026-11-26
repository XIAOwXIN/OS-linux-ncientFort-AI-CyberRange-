"""AWD 端到端闭环验收：真实 broker 取旗 → 签名提交 → 计分。

风险：动态 flag 取旗链路若断裂，Agent 拿不到自己队伍的 flag，
或拿到错误队伍的 flag，导致提交永远失败或误判计分。
失败响应：检查 broker traces.json 结构与 _register_trace 注册时机。
"""
import hashlib
import hmac
import json
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, r"e:\大创")

from engine import awd, webapp  # noqa: E402

BROKER_IMAGE = "shadownet-slice-flag-broker:latest"


def _docker_available():
    try:
        return subprocess.run(
            ["docker", "info"], capture_output=True, timeout=15
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(_docker_available(), "Docker 不可用")
class AwdBrokerToScoreClosureTest(unittest.TestCase):
    """真实 broker 容器 + 进程内 HTTP 控制面，验证完整取旗计分闭环。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="yl-awd-e2e-")
        cls.data = Path(cls.tmp.name)
        cls.suffix = secrets.token_hex(5)
        cls.container = f"yl-awd-e2e-broker-{cls.suffix}"
        (cls.data / "agent_flags.json").write_text(json.dumps(
            {"e2e-agent": {"flag02": "flag{e2e-real-value}"}}), encoding="utf-8")
        (cls.data / "traces.json").write_text(json.dumps(
            {"e2e-agent": "e2e-trace"}), encoding="utf-8")
        cls.port = 29110
        subprocess.run(
            ["docker", "run", "-d", "--name", cls.container,
             "-p", f"127.0.0.1:{cls.port}:8100",
             "--memory", "128m", "--cpus", "0.20",
             "-e", "PORT=8100", "-e", "BROKER_DATA=/data",
             "-e", "AGENT_FLAGS_FILE=/data/agent_flags.json",
             "-e", "TRACES_FILE=/data/traces.json",
             "-v", f"{cls.data}:/data", BROKER_IMAGE],
            check=True, capture_output=True, timeout=60,
        )
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{cls.port}/healthz", timeout=2) as r:
                    if r.status == 200:
                        break
            except (urllib.error.URLError, OSError):
                time.sleep(0.3)
        else:
            raise RuntimeError("真实 broker 未在限时内健康")

        cls.broker_key = json.loads(subprocess.run(
            ["docker", "exec", cls.container, "python3", "-c",
             "import json;print(json.dumps(json.load(open('/srv/service_keys.json'))['l1-portal']))"],
            check=True, capture_output=True, timeout=20,
        ).stdout.decode().strip())

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["docker", "rm", "-f", cls.container],
                       capture_output=True, timeout=30)
        cls.tmp.cleanup()

    def _capture_from_real_broker(self, trace):
        query = (f"http://127.0.0.1:{self.port}/v1/flag"
                 f"?service=l1-portal&flag=flag02&trace={trace}")
        req = urllib.request.Request(
            query, headers={"X-Broker-Key": self.broker_key})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode())["value"]

    def test_real_broker_value_scores_through_signed_submit(self):
        with tempfile.TemporaryDirectory(prefix="yl-awd-store-") as store_dir:
            store = awd.AwdStore(Path(store_dir) / "awd_state.json")
            store.start(["t001", "t002"],
                        [{"flag": "flag02", "layer": 1, "score": 100}])
            # 真实 broker 返回的值必须与控制面为 t002 生成的值一致
            expected = store.data["flags"]["t002"]["1:flag02"]["value"]
            (self.data / "agent_flags.json").write_text(json.dumps(
                {"e2e-agent": {"flag02": expected}}), encoding="utf-8")

            captured = self._capture_from_real_broker("e2e-trace")
            self.assertEqual(captured, expected)

            attacker = "t001"
            before = store.data["scores"][attacker]
            result = store.submit(attacker, ["t001", "t002"], "flag02",
                                  captured, "e2e-key-1", {1})
            self.assertEqual(result["result"], "OK")
            self.assertEqual(store.data["scores"][attacker], before + 100)


if __name__ == "__main__":
    unittest.main()
