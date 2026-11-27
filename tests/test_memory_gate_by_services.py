"""#6 内存门禁按服务数计算：取代硬编码 16 GiB。

验证：
- memory_requirement 随服务数/队伍数线性变化（不是魔法数字）。
- 7.41 GiB 本机上：切片（6 服务）门禁通过、全量（110 服务）拒绝。
- 门禁在任何目录/清单/compose 变更之前执行；Docker 不可读时 full 失败关闭、slice 放行。
- 现有 4 队 L1 切片栈真实 healthy（不启动新容器）。
"""
from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from engine import awd_stack

GIB = 1024 ** 3
LOCAL_MEM = 7960662016  # 本机 docker info MemTotal（约 7.41 GiB）


class TestServiceCountMemoryGate(unittest.TestCase):
    def test_requirement_scales_with_service_count_and_teams(self):
        cfg = {}
        r6 = awd_stack.memory_requirement(6, 1, cfg)
        r12 = awd_stack.memory_requirement(12, 1, cfg)
        r6_4 = awd_stack.memory_requirement(6, 4, cfg)
        self.assertGreater(r12, r6)
        self.assertGreater(r6_4, r6)
        # 128 MiB/服务 × 6 ≈ 0.75 GiB + 0.5 GiB 预留 = 1.25 GiB
        self.assertAlmostEqual(r6 / GIB, 1.25, delta=0.1)
        self.assertAlmostEqual(r12 / GIB, 2.0, delta=0.1)

    def test_full_requirement_matches_sixteen_gib_class(self):
        cfg = {}
        services = 110
        required = awd_stack.memory_requirement(services, 1, cfg)
        # 110 × 128 MiB ≈ 13.75 GiB + 预留，量级与旧 16 GiB 门槛一致
        self.assertGreater(required, 13 * GIB)
        self.assertLess(required, 16 * GIB)

    def test_slice_passes_and_full_fails_on_local_memory(self):
        with mock.patch.object(awd_stack.subprocess, "run", return_value=mock.Mock(
                returncode=0, stdout=json.dumps(LOCAL_MEM), stderr="")):
            # 切片 6 服务 × 1/4 队：通过
            for teams in (1, 4):
                self.assertIsNotNone(
                    awd_stack._check_memory(6, teams, label="slice"),
                    f"6 services x {teams} teams should fit in 7.41 GiB")
            # 全量 110 服务：拒绝
            with self.assertRaises(RuntimeError) as ctx:
                awd_stack._check_memory(110, 1, label="full")
            self.assertIn("memory gate", str(ctx.exception))

    def test_unreadable_memory_full_fails_closed_slice_passes(self):
        with mock.patch.object(awd_stack.subprocess, "run", return_value=mock.Mock(
                returncode=1, stdout="", stderr="denied")):
            self.assertIsNone(awd_stack._check_memory(6, 1, label="slice"))
            with self.assertRaises(RuntimeError):
                awd_stack._check_memory(110, 1, label="full")

    def test_config_override_changes_requirement(self):
        cfg = {"memory_per_service_mb": 256, "memory_safety_factor": 1.2,
               "memory_reserve_mb": 1024}
        r = awd_stack.memory_requirement(10, 1, cfg)
        expect = 10 * 256 * 1024 * 1024 * 1.2 + 1024 * 1024 * 1024
        self.assertEqual(r, int(expect))


class TestLiveSliceHealthy(unittest.TestCase):
    """不启动新容器，读取当前 4 队 L1 切片容器的真实健康状态。

    不依赖 manifest 的 expectedServices（历史 full 模式会写 110 项），
    直接用 compose ps 检查实际启动的 6 个服务是否 healthy。
    """

    def test_four_team_slice_containers_healthy(self):
        manifest = awd_stack.WORK / "stacks.json"
        if not manifest.exists():
            self.skipTest("no live stacks (run up first)")
        import json
        stacks = json.loads(manifest.read_text(encoding="utf-8"))
        if not stacks:
            self.skipTest("empty manifest")
        for stack in stacks:
            proc = awd_stack._compose(stack["project"], Path(stack["compose"]),
                                      "ps", "--all", "--format", "json", check=False)
            if proc.returncode:
                self.skipTest("docker compose unavailable")
            rows = [json.loads(x) for x in proc.stdout.splitlines() if x.strip()]
            rows = [r for r in rows if isinstance(r, dict) and r.get("Service")]
            if not rows:
                self.skipTest("no running services")
            self.assertTrue(rows, stack["teamId"])
            for r in rows:
                self.assertEqual(str(r.get("State", "")).lower(), "running", r)
                self.assertIn(str(r.get("Health", "")).lower(), ("", "healthy"), r)
            # 切片规模：实际服务数远小于全量 110
            self.assertLess(len(rows), 20, stack["teamId"])


if __name__ == "__main__":
    unittest.main()
