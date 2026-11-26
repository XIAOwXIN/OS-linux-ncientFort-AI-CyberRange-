"""编排层安全约束：compose 必须施加只读根文件系统、能力丢弃与 tmpfs。

风险：镜像修好后容器仍以 CapDrop=null/ReadOnly=false 运行，
任何 RCE 都可直接读 service_keys.json，AWD 公平性失效。
失败响应：检查 _rewrite_compose 的 _harden_service 注入；
不得通过关闭 read_only 或 --user 0 绕过。
"""
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import awd_stack

SAMPLE = """services:
  l1-portal:
    build:
      context: .
      dockerfile: services/l1-portal/Dockerfile
    ports:
      - "8000:8000"
    networks:
      - n1
  flag-broker:
    build:
      context: .
      dockerfile: services/flag-broker/Dockerfile
    expose:
      - "8100"
    networks:
      - n1
  l1-decoy:
    build:
      context: .
      dockerfile: services/decoy/Dockerfile
    expose:
      - "8080"

networks:
  n1:
    ipam:
      config:
        - subnet: 10.210.17.0/24
"""


class ComposeHardeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = Path(self.tmp.name) / "docker-compose.yml"
        self.src.write_text(SAMPLE, encoding="utf-8")

    def _rewrite(self, idx=0):
        dst = Path(self.tmp.name) / f"out-{idx}.yml"
        awd_stack._rewrite_compose(self.src, dst, idx)
        return dst.read_text(encoding="utf-8")

    def _service_block(self, text, name):
        start = text.index(f"\n  {name}:\n") + 1
        # 下一个服务键：换行 + 恰好 2 空格 + 名字 + 冒号
        rest = text[start + 1:]
        m = re.search(r"\n  [A-Za-z0-9_.-]+:\s*\n", rest)
        return text[start:] if not m else text[start:start + 1 + m.start()]

    def test_every_service_gets_read_only_and_cap_drop(self):
        text = self._rewrite()
        for svc in ("l1-portal", "flag-broker", "l1-decoy"):
            block = self._service_block(text, svc)
            self.assertIn("read_only: true", block, f"{svc} 缺 read_only")
            self.assertIn("cap_drop: [ALL]", block, f"{svc} 缺 cap_drop")
            self.assertIn("no-new-privileges", block, f"{svc} 缺 no-new-privileges")

    def test_tmpfs_mounted_for_tmp(self):
        text = self._rewrite()
        block = self._service_block(text, "l1-portal")
        self.assertIn("/tmp:", block)
        self.assertIn("noexec", block)
        self.assertIn("nosuid", block)

    def test_hardening_is_idempotent(self):
        """重复改写不应叠加多份安全配置。"""
        once = self._rewrite()
        dst2 = Path(self.tmp.name) / "twice.yml"
        Path(self.tmp.name, "once.yml").write_text(once, encoding="utf-8")
        awd_stack._rewrite_compose(Path(self.tmp.name, "once.yml"), dst2, 0)
        self.assertEqual(dst2.read_text(encoding="utf-8").count("read_only: true"), 3)

    def test_hardening_does_not_touch_networks_section(self):
        text = self._rewrite()
        # 定位顶层 networks: 段（行首无缩进），而非服务内部的 networks: 键
        m = re.search(r"^networks:\s*$", text, flags=re.M)
        self.assertIsNotNone(m, "缺少顶层 networks 段")
        nets = text[m.start():]
        self.assertNotIn("read_only", nets)
        self.assertNotIn("cap_drop", nets)


if __name__ == "__main__":
    unittest.main()
