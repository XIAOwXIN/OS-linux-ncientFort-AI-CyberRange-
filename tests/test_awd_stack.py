"""AWD P0 编排：端口重写、子网偏移、flag 隔离与状态解析（不依赖 Docker）。"""
from __future__ import annotations

import json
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
  l1-jump:
    build:
      context: .
    ports:
      - "8001:8000"
    networks:
      - n1
      - n2
  l1-telnet:
    ports:
      - "2323:23"
  flag-broker:
    expose:
      - "8100"

networks:
  n1:
    ipam:
      config:
        - subnet: 10.210.17.0/24
  n2:
    ipam:
      config:
        - subnet: 10.113.6.0/24
"""


class TestAwdStack(unittest.TestCase):
    def setUp(self):
        self.docker = mock.patch.object(awd_stack.subprocess, "run", return_value=mock.Mock(
            returncode=0, stdout="", stderr="")).start()
        self.addCleanup(mock.patch.stopall)
        self.tmp = tempfile.TemporaryDirectory()
        mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)).start()
        self.src = Path(self.tmp.name) / "docker-compose.yml"
        self.src.write_text(SAMPLE, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _rewrite(self, idx: int) -> str:
        dst = Path(self.tmp.name) / f"out-{idx}.yml"
        awd_stack._rewrite_compose(self.src, dst, idx)
        return dst.read_text(encoding="utf-8")

    def test_port_rewrite_is_per_service_not_container_port(self):
        text = self._rewrite(0)
        # l1-portal 与 l1-jump 容器端口都是 8000，宿主端口必须不同
        self.assertIn('"19000:8000"', text)
        self.assertIn('"19001:8000"', text)
        self.assertIn('"19002:23"', text)
        self.assertNotIn('"8000:8000"', text)
        self.assertNotIn('"8001:8000"', text)

    def test_port_rewrite_scales_per_team(self):
        text = self._rewrite(2)
        self.assertIn('"19020:8000"', text)
        self.assertIn('"19021:8000"', text)

    def test_build_context_becomes_absolute(self):
        text = self._rewrite(0)
        self.assertNotRegex(text, r"context:\s*\.\s*$")
        self.assertIn("context:", text)

    def test_subnet_shift_is_isolated_and_stable(self):
        a, b = self._rewrite(0), self._rewrite(1)
        sub_a = [ln for ln in a.splitlines() if "subnet:" in ln]
        sub_b = [ln for ln in b.splitlines() if "subnet:" in ln]
        self.assertEqual(2, len(sub_a))
        self.assertNotEqual(sub_a, sub_b, "不同队伍的子网必须不同")
        self.assertIn("10.210.", a)
        self.assertRegex(a, r"subnet: 10\.210\.\d+\.0/24")

    def test_host_ports_stride(self):
        with mock.patch.object(awd_stack, "SHADOWNET", Path(self.tmp.name)):
            ports = awd_stack._host_ports(1)
        self.assertEqual(19010, ports["l1-portal"])
        self.assertEqual(19011, ports["l1-jump"])
        self.assertEqual(19012, ports["l1-telnet"])

    def test_status_parses_compose_json_lines(self):
        manifest = Path(self.tmp.name) / "stacks.json"
        manifest.write_text(json.dumps([{
            "teamId": "t001", "project": "yl-awd-t001",
            "compose": str(self.src), "hostPorts": {"l1-portal": 19000},
        }]), encoding="utf-8")
        fake = mock.Mock(returncode=0, stdout=(
            '{"Service":"l1-portal","State":"running","Health":"healthy"}\n'
            '{"Service":"l1-sso","State":"running","Health":"starting"}\n'), stderr="")
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", return_value=fake):
            out = awd_stack.status()
        self.assertTrue(out["ok"])
        row = out["stacks"][0]
        self.assertEqual((row["services"], row["running"], row["healthy"]), (2, 2, 1))

    def test_status_without_manifest(self):
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name) / "none"):
            out = awd_stack.status()
        self.assertFalse(out["ok"])
        self.assertIn("hint", out)

    def _repo(self) -> Path:
        repo = Path(self.tmp.name) / "repo"
        (repo / "flags").mkdir(parents=True, exist_ok=True)
        (repo / "docker-compose.yml").write_text(SAMPLE, encoding="utf-8")
        for n in (1, 2, 41):
            (repo / "flags" / f"flag{n:02d}.txt").write_text("flag{src}\n", encoding="utf-8")
        (repo / ".env").write_text(
            "DYNAMIC_FLAG_PATH_2=old\\flag02.txt\nDEPLOY_SECRET=abc\n", encoding="utf-8")
        return repo

    def test_prepare_team_generates_isolated_flags_and_env(self):
        repo = self._repo()
        work = Path(self.tmp.name)
        with mock.patch.object(awd_stack, "WORK", work):
            awd_stack._prepare_team("t001", 0, repo, {})
        team = work / "t001"
        val2 = (team / "flags" / "flag02.txt").read_text(encoding="utf-8").strip()
        self.assertTrue(val2.startswith("flag{") and val2 != "flag{src}")
        env = (team / ".env").read_text(encoding="utf-8")
        self.assertIn(f"DYNAMIC_FLAG_PATH_2={team / 'flags' / 'flag02.txt'}", env)
        self.assertIn("DEPLOY_SECRET=abc", env)
        self.assertIn("FLAG_BROKER_DIR=", env)
        self.assertNotIn("COMPOSE_PROJECT=", env)

    def test_prepare_team_is_idempotent(self):
        repo = self._repo()
        work = Path(self.tmp.name)
        with mock.patch.object(awd_stack, "WORK", work):
            awd_stack._prepare_team("t001", 0, repo, {})
            first = (work / "t001" / "flags" / "flag01.txt").read_text()
            awd_stack._prepare_team("t001", 0, repo, {})
            second = (work / "t001" / "flags" / "flag01.txt").read_text()
        self.assertEqual(first, second, "重复编排不应轮换 flag")

    def test_layer_networks_map_unlocked_layers_to_project_networks(self):
        networks = awd_stack.layer_networks("yl-awd-t001", {1, 3})
        self.assertEqual(networks, {
            "yl-awd-t001_n1", "yl-awd-t001_n3",
            "yl-awd-t001_nb1", "yl-awd-t001_nb4",
        })

    def test_network_sync_connects_new_and_disconnects_stale_layers(self):
        calls = []

        def fake_network(action, network, container):
            calls.append((action, network, container))

        awd_stack.sync_network_access(
            "yl-awd-t001", "attacker-1", {1, 2}, {1}, runner=fake_network
        )
        self.assertEqual(calls, [
            ("connect", "yl-awd-t001_n2", "attacker-1"),
        ])

    def test_network_sync_does_not_disconnect_entry_layer(self):
        calls = []

        def fake_network(action, network, container):
            calls.append((action, network, container))

        awd_stack.sync_network_access(
            "yl-awd-t001", "attacker-1", set(), {1}, runner=fake_network
        )
        self.assertEqual(calls, [])

    def test_lifecycle_stop_is_idempotent_and_cleans_manifest(self):
        manifest = Path(self.tmp.name) / "stacks.json"
        manifest.write_text(json.dumps([{
            "teamId": "t001", "project": "yl-awd-t001",
            "compose": str(self.src), "hostPorts": {}, "status": "running",
        }]), encoding="utf-8")
        calls = []

        def fake_compose(project, compose, *args, **kwargs):
            calls.append((project, args))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", side_effect=fake_compose):
            first = awd_stack.stop()
            second = awd_stack.stop()
        self.assertEqual(first["removed"], 1)
        self.assertEqual(second["removed"], 0)
        self.assertEqual(calls[0][1], ("down",))

    def test_rebuild_stops_before_starting_stack(self):
        manifest = Path(self.tmp.name) / "stacks.json"
        manifest.write_text(json.dumps([{
            "teamId": "t001", "project": "yl-awd-t001",
            "compose": str(self.src), "hostPorts": {}, "status": "running",
            "mode": "slice", "requestedServices": ["l1-portal"],
            "expectedServices": ["l1-portal"],
        }]), encoding="utf-8")
        calls = []

        def fake_compose(project, compose, *args, **kwargs):
            calls.append(args)
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", side_effect=fake_compose):
            result = awd_stack.rebuild("t001", build=False)
        self.assertTrue(result["ok"])
        self.assertEqual(calls[0], ("down", "-v"))
        self.assertEqual(calls[1], ("up", "-d", "l1-portal"))

    def test_rebuild_failure_marks_stack_failed(self):
        manifest = Path(self.tmp.name) / "stacks.json"
        manifest.write_text(json.dumps([{
            "teamId": "t001", "project": "yl-awd-t001",
            "compose": str(self.src), "hostPorts": {}, "status": "running",
            "mode": "slice", "requestedServices": ["l1-portal"],
            "expectedServices": ["l1-portal"],
        }]), encoding="utf-8")
        calls = []

        def fake_compose(project, compose, *args, **kwargs):
            calls.append(args)
            if args[0] == "up":
                raise RuntimeError("compose up failed")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", side_effect=fake_compose):
            result = awd_stack.rebuild("t001", build=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "REBUILD_FAILED")
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(saved[0]["status"], "failed")

    def test_up_failure_retains_failed_cleanup_record(self):
        repo = self._repo()
        calls = []

        def fake_compose(project, compose, *args, **kwargs):
            calls.append(args)
            if args[0] == "config":
                return mock.Mock(returncode=0, stdout="l1-portal\n", stderr="")
            raise RuntimeError("compose up failed")

        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name) / "work"), \
                mock.patch.object(awd_stack, "SHADOWNET", repo), \
                mock.patch.object(awd_stack, "_compose", side_effect=fake_compose):
            with self.assertRaises(RuntimeError):
                awd_stack.up(teams=1, build=False)
        saved = json.loads((Path(self.tmp.name) / "work" / "stacks.json").read_text())
        self.assertEqual(saved[0]["status"], "cleanup_failed")
        self.assertEqual(calls[-1], ("down", "-v"))

    def _saved(self, **fields):
        row = {"teamId": "t001", "project": "yl-awd-t001",
               "compose": str(self.src), "hostPorts": {}, "status": "starting",
               "mode": "slice", "requestedServices": ["l1-portal"],
               "expectedServices": ["l1-portal", "flag-broker"]}
        row.update(fields)
        manifest = Path(self.tmp.name) / "stacks.json"
        manifest.write_text(json.dumps([row]), encoding="utf-8")
        return manifest

    def test_cli_full_is_explicit(self):
        with mock.patch.object(awd_stack, "up", return_value={}) as start:
            awd_stack.main(["up", "--full", "--teams", "1", "--no-build"])
        self.assertEqual(start.call_args.kwargs["services"], [])

    def test_cli_full_and_services_conflict(self):
        with mock.patch.object(awd_stack, "up") as start:
            self.assertEqual(awd_stack.main(["up", "--full", "--services", "l1-portal"]), 2)
        start.assert_not_called()

    def test_full_memory_gate_runs_before_any_mutation(self):
        # 门禁按服务数计算：用「所需内存 - 1」模拟不足，验证在任何变更之前拒绝
        required = awd_stack.memory_requirement(
            len(awd_stack._all_compose_services()), 1)
        for memory in (required - 1, 0, "bad"):
            with self.subTest(memory=memory), \
                    mock.patch.object(awd_stack, "WORK", Path(self.tmp.name) / "absent"), \
                    mock.patch.object(awd_stack.subprocess, "run", return_value=mock.Mock(
                        returncode=0, stdout=json.dumps(memory), stderr="")), \
                    mock.patch.object(awd_stack, "_prepare_team") as prepare, \
                    mock.patch.object(awd_stack, "_compose") as compose:
                with self.assertRaises(RuntimeError):
                    awd_stack.up(teams=1, services=[])
                prepare.assert_not_called()
                compose.assert_not_called()
                self.assertFalse((Path(self.tmp.name) / "absent").exists())

    def test_full_and_slice_persist_resolved_services(self):
        repo = self._repo()
        for services, mode in (([], "full"), (None, "slice")):
            work = Path(self.tmp.name) / mode
            calls = []

            def fake_compose(project, compose, *args, **kwargs):
                calls.append(args)
                return mock.Mock(returncode=0, stdout="l1-portal\nflag-broker\n", stderr="")

            with mock.patch.object(awd_stack, "WORK", work), \
                    mock.patch.object(awd_stack, "SHADOWNET", repo), \
                    mock.patch.object(awd_stack.subprocess, "run", return_value=mock.Mock(
                        returncode=0, stdout=str(16 * 1024**3), stderr="")), \
                    mock.patch.object(awd_stack, "_compose", side_effect=fake_compose):
                result = awd_stack.up(teams=1, build=False, services=services)
            saved = json.loads((work / "stacks.json").read_text())[0]
            self.assertEqual(saved["mode"], mode)
            self.assertEqual(saved["expectedServices"], ["l1-portal", "flag-broker"])
            requested = [] if mode == "full" else awd_stack._awd_cfg()["slice_services"]
            self.assertEqual(saved["requestedServices"], requested)
            self.assertEqual(calls[0], ("config", "--services", *requested))
            self.assertEqual(calls[1], ("up", "-d", *requested))
            self.assertTrue(result["ok"])

    def test_attack_matrix_connects_only_unlocked_victim_layers(self):
        work = Path(self.tmp.name)
        # 旧状态：t001 已能打 t002 的 L1+L2，本轮 t001 失去 2★ 点，应收回 L2
        (work / "access.json").write_text(json.dumps({
            "yl-awd-t001": {"t001": ["yl-awd-t001_n1"], "t002": ["yl-awd-t001_n1"]},
            "yl-awd-t002": {"t001": ["yl-awd-t002_n1", "yl-awd-t002_n2"],
                            "t002": ["yl-awd-t002_n1"]},
        }), encoding="utf-8")
        calls = []

        def fake_network(action, network, container):
            calls.append((action, network, container))

        with mock.patch.object(awd_stack, "WORK", work):
            out = awd_stack.sync_attack_matrix({
                "t001": {"t001": {1}, "t002": {1}},
                "t002": {"t001": {1, 2}, "t002": {1}},
            }, runner=fake_network)
        self.assertEqual(out["ok"], True)
        self.assertEqual(sorted(calls), [
            # t002 本轮解锁 L2，其攻击容器接入 t001 的 n2 与分支 nb1
            ("connect", "yl-awd-t001_n2", "yl-awd-t002-attacker"),
            ("connect", "yl-awd-t001_nb1", "yl-awd-t002-attacker"),
            # t001 本轮只有 L1，接入 t002 的分支 nb1
            ("connect", "yl-awd-t002_nb1", "yl-awd-t001-attacker"),
            # t001 失去 2★，从 t002 的 n2 断开；入口 n1 保留
            ("disconnect", "yl-awd-t002_n2", "yl-awd-t001-attacker"),
        ])
        saved = json.loads((work / "access.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["yl-awd-t002"]["t001"],
                         ["yl-awd-t002_n1", "yl-awd-t002_nb1"])

    def test_attack_matrix_accepts_legacy_bare_network_names(self):
        """早期 access.json 只存裸名，读取时必须补全前缀，否则会把无效网络名发给 Docker。"""
        work = Path(self.tmp.name)
        (work / "access.json").write_text(json.dumps({
            "yl-awd-t002": {"t001": ["n1", "n2"]}}), encoding="utf-8")
        calls = []
        with mock.patch.object(awd_stack, "WORK", work):
            out = awd_stack.sync_attack_matrix(
                {"t001": {"t002": {1}}}, runner=lambda *a: calls.append(a))
        self.assertEqual(out["ok"], True)
        self.assertEqual(sorted(calls), [
            # n1 保留（入口层），n2 断开（失去 2★），nb1 补齐（层1 的分支网络）
            ("connect", "yl-awd-t002_nb1", "yl-awd-t001-attacker"),
            ("disconnect", "yl-awd-t002_n2", "yl-awd-t001-attacker"),
        ])
        saved = json.loads((work / "access.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["yl-awd-t002"]["t001"],
                         ["yl-awd-t002_n1", "yl-awd-t002_nb1"])

    def test_attack_matrix_without_attacker_records_layers_only(self):
        work = Path(self.tmp.name)
        with mock.patch.object(awd_stack, "WORK", work):
            out = awd_stack.sync_attack_matrix(
                {"t001": {"t002": {1, 3}}}, attacker=lambda team_id: None)
        self.assertEqual(out["ok"], True)
        self.assertEqual(out["skipped"], ["t001"])
        saved = json.loads((work / "access.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["yl-awd-t002"]["t001"],
                         ["yl-awd-t002_n1", "yl-awd-t002_n3",
                          "yl-awd-t002_nb1", "yl-awd-t002_nb4"])

    def test_attack_matrix_reports_network_failure(self):
        work = Path(self.tmp.name)
        with mock.patch.object(awd_stack, "WORK", work):
            out = awd_stack.sync_attack_matrix(
                {"t001": {"t002": {1, 2}}},
                attacker=lambda team_id: "c",
                runner=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertEqual(out["ok"], False)
        self.assertEqual(out["code"], "NETWORK_SYNC_FAILED")

    def test_existing_manifest_is_never_overwritten_by_up(self):
        manifest = self._saved()
        original = manifest.read_bytes()
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_prepare_team") as prepare, \
                mock.patch.object(awd_stack, "_compose") as compose:
            with self.assertRaises(RuntimeError):
                awd_stack.up(teams=1)
        prepare.assert_not_called()
        compose.assert_not_called()
        self.assertEqual(manifest.read_bytes(), original)

    def test_status_validates_process_json_missing_and_health(self):
        self._saved()
        cases = [
            (1, "[]", False, ["l1-portal", "flag-broker"]),
            (0, "bad json", False, ["l1-portal", "flag-broker"]),
            (0, '[{"Service":"l1-portal","State":"running","Health":""}]', False, ["flag-broker"]),
            (0, '[{"Service":"l1-portal","State":"exited"},{"Service":"flag-broker","State":"running"}]', False, []),
            (0, '[{"Service":"l1-portal","State":"running","Health":"unhealthy"},{"Service":"flag-broker","State":"running"}]', False, []),
            (0, '[\n{"Service":"l1-portal","State":"running","Health":"healthy"},\n{"Service":"flag-broker","State":"running"}\n]', True, []),
        ]
        for code, stdout, ready, missing in cases:
            with self.subTest(stdout=stdout), \
                    mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                    mock.patch.object(awd_stack, "_compose", return_value=mock.Mock(
                        returncode=code, stdout=stdout, stderr="ps failed" if code else "")) as compose:
                result = awd_stack.status()
            row = result["stacks"][0]
            self.assertEqual(result["ready"], ready)
            self.assertEqual(row["ready"], ready)
            self.assertEqual(row["missing"], missing)
            self.assertIn("--all", compose.call_args.args)
            if code or stdout == "bad json":
                self.assertFalse(result["ok"])
                self.assertTrue(row["error"])

    def test_stop_failure_keeps_failed_records(self):
        manifest = self._saved()
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", return_value=mock.Mock(
                    returncode=1, stdout="", stderr="cannot remove")):
            result = awd_stack.stop()
        self.assertFalse(result["ok"])
        self.assertEqual(result["removed"], 0)
        self.assertEqual(json.loads(manifest.read_text())[0]["status"], "stop_failed")

    def test_full_rebuild_gates_before_down(self):
        manifest = self._saved(mode="full", requestedServices=[])
        original = manifest.read_bytes()
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack.subprocess, "run", return_value=mock.Mock(
                    returncode=0, stdout=str(8 * 1024**3), stderr="")), \
                mock.patch.object(awd_stack, "_compose") as compose:
            result = awd_stack.rebuild("t001", build=False)
        self.assertFalse(result["ok"])
        compose.assert_not_called()
        self.assertEqual(manifest.read_bytes(), original)

    def test_rebuild_down_failure_does_not_start(self):
        self._saved()
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", return_value=mock.Mock(
                    returncode=1, stdout="", stderr="down failed")) as compose:
            result = awd_stack.rebuild("t001", build=False)
        self.assertFalse(result["ok"])
        self.assertEqual(compose.call_count, 1)

    def test_legacy_rebuild_does_not_fall_back_to_config(self):
        manifest = self._saved()
        row = json.loads(manifest.read_text())[0]
        del row["requestedServices"]
        manifest.write_text(json.dumps([row]))
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose") as compose:
            result = awd_stack.rebuild("t001", build=False)
        self.assertFalse(result["ok"])
        compose.assert_not_called()

    def test_multi_team_failure_cleans_failed_team_and_prior_team(self):
        repo = self._repo()
        work = Path(self.tmp.name) / "multi"
        calls = []

        def fake_compose(project, compose, *args, **kwargs):
            calls.append((project, args))
            if args[0] == "up" and project.endswith("t002"):
                return mock.Mock(returncode=1, stdout="", stderr="partial up")
            if args[0] == "down" and project.endswith("t001"):
                return mock.Mock(returncode=1, stdout="", stderr="cleanup failed")
            return mock.Mock(returncode=0, stdout="l1-portal\n", stderr="")

        with mock.patch.object(awd_stack, "WORK", work), \
                mock.patch.object(awd_stack, "SHADOWNET", repo), \
                mock.patch.object(awd_stack, "_compose", side_effect=fake_compose):
            with self.assertRaisesRegex(RuntimeError, "partial up"):
                awd_stack.up(teams=2, services=["l1-portal"], build=False)
        self.assertEqual(calls[-2:], [("yl-awd-t002", ("down", "-v")),
                                     ("yl-awd-t001", ("down", "-v"))])
        saved = json.loads((work / "stacks.json").read_text())
        self.assertEqual([st["teamId"] for st in saved], ["t001"])
        self.assertEqual(saved[0]["status"], "cleanup_failed")

    def test_attacker_defaults_and_safe_run_arguments(self):
        with mock.patch.object(awd_stack, "_awd_cfg", return_value={}):
            self.assertEqual(awd_stack.attacker_name("t001"), "yl-awd-t001-attacker")
            args = awd_stack.attacker_run_args("t001")
        self.assertEqual(args[:5], ["docker", "run", "-d", "--name", "yl-awd-t001-attacker"])
        self.assertIn("yl-awd-t001_n1", args)
        self.assertIn("yinglei/awd-attacker:bookworm-v1", args)
        self.assertEqual(args[-2:], ["sleep", "infinity"])
        self.assertNotIn("--privileged", args)
        self.assertNotIn("/var/run/docker.sock", args)
        self.assertNotIn("host", args)

    def test_prepare_team_records_attacker(self):
        repo = self._repo()
        work = Path(self.tmp.name)
        with mock.patch.object(awd_stack, "WORK", work):
            info = awd_stack._prepare_team("t001", 0, repo, {})
        self.assertEqual(info["attacker"], "yl-awd-t001-attacker")

    def test_up_failure_removes_attacker_before_stack_cleanup(self):
        repo = self._repo()
        work = Path(self.tmp.name) / "work"
        calls = []

        def fake_compose(project, compose, *args, **kwargs):
            calls.append(("compose", project, args))
            if args[0] == "config":
                return mock.Mock(returncode=0, stdout="l1-portal\n", stderr="")
            raise RuntimeError("compose up failed")

        with mock.patch.object(awd_stack, "WORK", work), \
                mock.patch.object(awd_stack, "SHADOWNET", repo), \
                mock.patch.object(awd_stack, "_compose", side_effect=fake_compose), \
                mock.patch.object(awd_stack, "_create_attacker", side_effect=lambda info: calls.append(("create", info["attacker"]))), \
                mock.patch.object(awd_stack, "_remove_attacker", side_effect=lambda info: calls.append(("remove", info["attacker"]))):
            with self.assertRaisesRegex(RuntimeError, "compose up failed"):
                awd_stack.up(teams=1, build=False)
        self.assertIn(("remove", "yl-awd-t001-attacker"), calls)

    def test_stop_and_rebuild_manage_attacker(self):
        manifest = self._saved(attacker="yl-awd-t001-attacker")
        calls = []
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", return_value=mock.Mock(returncode=0, stdout="", stderr="")), \
                mock.patch.object(awd_stack, "_remove_attacker", side_effect=lambda info: calls.append(("remove", info["attacker"]))), \
                mock.patch.object(awd_stack, "_create_attacker", side_effect=lambda info: calls.append(("create", info["attacker"]))):
            self.assertTrue(awd_stack.stop()["ok"])
        self.assertEqual(calls, [("remove", "yl-awd-t001-attacker")])

        manifest = self._saved(attacker="yl-awd-t001-attacker")
        calls.clear()
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", return_value=mock.Mock(returncode=0, stdout="", stderr="")), \
                mock.patch.object(awd_stack, "_remove_attacker", side_effect=lambda info: calls.append(("remove", info["attacker"]))), \
                mock.patch.object(awd_stack, "_create_attacker", side_effect=lambda info: calls.append(("create", info["attacker"]))):
            self.assertTrue(awd_stack.rebuild("t001", build=False)["ok"])
        self.assertEqual(calls, [("remove", "yl-awd-t001-attacker"),
                                 ("create", "yl-awd-t001-attacker")])

    def test_attacker_configuration_and_external_network(self):
        cfg = awd_stack._awd_cfg()
        self.assertEqual(cfg["attacker_image"], "yinglei/awd-attacker:bookworm-v1")
        self.assertEqual(cfg["attacker_command"], ["sleep", "infinity"])
        self.assertEqual(cfg["attacker_primary_network"], "entry")
        with mock.patch.object(awd_stack, "_awd_cfg", return_value={
                "attacker_image": "local/custom:v1", "attacker_command": ["sh", "-c", "sleep 123"],
                "attacker_primary_network": "bridge"}):
            args = awd_stack.attacker_run_args("t002")
        self.assertIn("bridge", args)
        self.assertEqual(args[-4:], ["local/custom:v1", "sh", "-c", "sleep 123"])

    def test_attacker_entry_network_is_the_only_egress_path(self):
        """n1 是靶场唯一 non-internal 网络，接入即可出网；开关只决定主网络，不承诺隔离外网。"""
        with mock.patch.object(awd_stack, "_awd_cfg", return_value={
                "attacker_image": "x:1", "attacker_primary_network": "entry"}):
            args = awd_stack.attacker_run_args("t001")
        self.assertEqual(args[args.index("--network") + 1], "yl-awd-t001_n1")
        self.assertNotIn("bridge", args)

    def test_attacker_run_args_apply_least_privilege(self):
        """攻击容器不得特权运行：丢弃全部能力、只读根、禁止提权、可写目录走 tmpfs。"""
        args = awd_stack.attacker_run_args("t001")
        self.assertIn("--cap-drop", args)
        self.assertEqual(args[args.index("--cap-drop") + 1], "ALL")
        caps = [args[i + 1] for i, a in enumerate(args) if a == "--cap-add"]
        # NET_RAW 供 nmap SYN 扫描；SETUID/SETGID 供 tcpdump 完成默认降权（实测缺一即失败）
        self.assertEqual(caps, ["NET_RAW", "SETUID", "SETGID"])
        self.assertIn("--read-only", args)
        self.assertEqual(args[args.index("--security-opt") + 1], "no-new-privileges:true")
        self.assertIn("/tmp", args[args.index("--tmpfs") + 1])
        self.assertNotIn("--privileged", args)
        self.assertNotIn("--user", args)
        self.assertNotIn("/var/run/docker.sock", " ".join(args))

    def test_attacker_never_uses_host_network(self):
        with mock.patch.object(awd_stack, "_awd_cfg", return_value={
                "attacker_image": "x:1", "attacker_primary_network": "bridge"}):
            args = awd_stack.attacker_run_args("t003")
        self.assertIn("bridge", args)
        self.assertNotIn("host", args)

    def test_missing_attacker_does_not_fail_p2_or_cache_unapplied_networks(self):
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)):
            out = awd_stack.sync_attack_matrix(
                {"t001": {"t002": {1, 2}}},
                runner=mock.Mock(side_effect=RuntimeError("No such container: yl-awd-t001-attacker")))
        self.assertTrue(out["ok"])
        self.assertEqual(out["skipped"], ["t001"])
        saved = json.loads((Path(self.tmp.name) / "access.json").read_text())
        self.assertNotIn("t001", saved.get("yl-awd-t002", {}))

    def test_create_attacker_connects_entry_networks_without_pull(self):
        info = {"teamId": "t001", "attacker": "yl-awd-t001-attacker"}
        with mock.patch.object(awd_stack, "_awd_cfg", return_value={}):
            awd_stack._create_attacker(info)
        cmds = [call.args[0] for call in self.docker.call_args_list]
        self.assertIn("--pull=never", cmds[0])
        self.assertEqual(cmds[1], ["docker", "network", "connect", "yl-awd-t001_nb1", info["attacker"]])

    def test_remove_attacker_is_idempotent_but_reports_real_failure(self):
        info = {"attacker": "yl-awd-t001-attacker"}
        self.docker.return_value = mock.Mock(returncode=1, stderr="No such container: c")
        awd_stack._remove_attacker(info)
        self.docker.return_value = mock.Mock(returncode=1, stderr="permission denied")
        with self.assertRaisesRegex(RuntimeError, "permission denied"):
            awd_stack._remove_attacker(info)

    def test_full_rebuild_replays_empty_selection(self):
        self._saved(mode="full", requestedServices=[])
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack.subprocess, "run", return_value=mock.Mock(
                    returncode=0, stdout=str(16 * 1024**3), stderr="")), \
                mock.patch.object(awd_stack, "_compose", return_value=mock.Mock(
                    returncode=0, stdout="", stderr="")) as compose:
            result = awd_stack.rebuild("t001", build=False)
        self.assertTrue(result["ok"])
        self.assertEqual(compose.call_args.args[2:], ("up", "-d"))

    def test_materialize_writes_store_values_into_team_flag_files(self):
        """awd_state.json 里的动态值必须真正落到靶场读的 flags/ 目录，否则提交永远对不上。"""
        from engine import awd as awd_mod
        work = Path(self.tmp.name)
        repo = self._repo()
        cfg = {}
        with mock.patch.object(awd_stack, "WORK", work):
            awd_stack._prepare_team("t001", 0, repo, cfg)
            store = awd_mod.AwdStore(work / "awd_state.json")
            store.start(["t001"], [{"flag": "flag01", "zone": 1, "score": 100},
                                   {"flag": "flag02", "zone": 2, "score": 200}])
            out = awd_stack.materialize_flags(["t001"], store=store)
        self.assertTrue(out["ok"])
        self.assertEqual(out["written"], ["t001"])
        for fid in ("flag01", "flag02"):
            on_disk = (work / "t001" / "flags" / f"{fid}.txt").read_text(encoding="utf-8").strip()
            in_store = store.data["flags"]["t001"][f"1:{fid}"]["value"]
            self.assertEqual(on_disk, in_store, f"{fid} 磁盘值与控制面不一致")

    def test_materialize_writes_agent_flags_for_unlocked_layers_only(self):
        from engine import awd as awd_mod
        work = Path(self.tmp.name)
        repo = self._repo()
        with mock.patch.object(awd_stack, "WORK", work):
            awd_stack._prepare_team("t001", 0, repo, {})
            awd_stack._prepare_team("t002", 1, repo, {})
            store = awd_mod.AwdStore(work / "awd_state.json")
            store.start(["t001", "t002"], [{"flag": "flag02", "zone": 1, "score": 200},
                                           {"flag": "flag16", "zone": 2, "score": 450}])
            awd_stack.materialize_flags(["t001", "t002"], store=store,
                                        agents={"t001": {"a1": {1}}, "t002": {}})
        broker = json.loads((work / "t001" / "broker-data" / "agent_flags.json")
                            .read_text(encoding="utf-8"))
        self.assertIn("flag02", broker["a1"], "已解锁 L1 应可读到 flag02")
        self.assertNotIn("flag16", broker["a1"], "未解锁 L2 不应下发 flag16")

    def test_materialize_keeps_previous_round_values(self):
        """轮换后旧轮次的值必须保留在 flags/ 里，否则轮次中途回滚会失配。"""
        from engine import awd as awd_mod
        work = Path(self.tmp.name)
        repo = self._repo()
        catalog = [{"flag": "flag01", "zone": 1, "score": 100}]
        with mock.patch.object(awd_stack, "WORK", work):
            awd_stack._prepare_team("t001", 0, repo, {})
            store = awd_mod.AwdStore(work / "awd_state.json")
            store.start(["t001"], catalog)
            first = (work / "t001" / "flags" / "flag01.txt").read_text().strip()
            awd_stack.materialize_flags(["t001"], store=store)
            store.advance(["t001"], catalog)
            awd_stack.materialize_flags(["t001"], store=store)
            second = (work / "t001" / "flags" / "flag01.txt").read_text().strip()
        self.assertNotEqual(first, second, "轮换后磁盘值必须更新")
        self.assertEqual(second, store.data["flags"]["t001"]["2:flag01"]["value"])

    def test_materialize_without_store_is_a_noop(self):
        work = Path(self.tmp.name)
        with mock.patch.object(awd_stack, "WORK", work):
            out = awd_stack.materialize_flags(["t001"], store=None)
        self.assertEqual(out, {"ok": True, "written": [], "skipped": ["t001"]})

    def test_bootstrap_starts_store_and_materializes_on_first_up(self):
        from engine import awd as awd_mod
        work = Path(self.tmp.name)
        repo = self._repo()
        catalog = [{"flag": "flag01", "zone": 1, "score": 100}]
        with mock.patch.object(awd_stack, "WORK", work):
            awd_stack._prepare_team("t001", 0, repo, {})
            store = awd_mod.AwdStore(work / "awd_state.json")
            out = awd_stack.bootstrap_awd(["t001"], store=store, catalog=catalog)
            value = (work / "t001" / "flags" / "flag01.txt").read_text().strip()
        self.assertTrue(out["ok"])
        self.assertEqual(store.data["round"], 1)
        self.assertEqual(value, store.data["flags"]["t001"]["1:flag01"]["value"])
        self.assertEqual(out["written"], ["t001"])

    def test_bootstrap_does_not_reset_an_in_progress_match(self):
        from engine import awd as awd_mod
        work = Path(self.tmp.name)
        repo = self._repo()
        catalog = [{"flag": "flag01", "zone": 1, "score": 100}]
        with mock.patch.object(awd_stack, "WORK", work):
            awd_stack._prepare_team("t001", 0, repo, {})
            store = awd_mod.AwdStore(work / "awd_state.json")
            store.start(["t001"], catalog)
            store.data["scores"]["t001"] = 500
            store.save()
            before = store.data["flags"]["t001"]["1:flag01"]["value"]
            out = awd_stack.bootstrap_awd(["t001"], store=store, catalog=catalog)
            after = store.data["flags"]["t001"]["1:flag01"]["value"]
        self.assertTrue(out["ok"])
        self.assertEqual(store.data["round"], 1, "不得重置进行中的对局")
        self.assertEqual(store.data["scores"]["t001"], 500)
        self.assertEqual(before, after)

    def test_bootstrap_without_catalog_reports_and_writes_nothing(self):
        from engine import awd as awd_mod
        work = Path(self.tmp.name)
        with mock.patch.object(awd_stack, "WORK", work):
            store = awd_mod.AwdStore(work / "awd_state.json")
            out = awd_stack.bootstrap_awd(["t001"], store=store, catalog=[])
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "NO_CATALOG")
        self.assertEqual(store.data.get("round", 0), 0)

    def test_attacker_image_uses_bookworm_slim(self):
        text = (awd_stack.ROOT / "docker" / "attacker" / "Dockerfile").read_text()
        self.assertIn("FROM debian:bookworm-slim", text)
        self.assertIn('CMD ["sleep", "infinity"]', text)

    def test_attacker_image_ships_confirmed_toolset(self):
        text = (awd_stack.ROOT / "docker" / "attacker" / "Dockerfile").read_text()
        for tool in ("curl", "wget", "dnsutils", "iproute2", "netcat-openbsd",
                     "nmap", "tcpdump", "traceroute", "openssl", "openssh-client",
                     "socat", "jq", "python3"):
            self.assertIn(tool, text, f"缺少工具 {tool}")
        for heavy in ("masscan", "sqlmap", "hydra", "metasploit"):
            self.assertNotIn(heavy, text, f"{heavy} 需先确认比赛规则")

    def test_create_attacker_invalidates_previous_access(self):
        work = Path(self.tmp.name)
        (work / "access.json").write_text(json.dumps({
            "yl-awd-t002": {"t001": ["yl-awd-t002_n1"], "t003": ["yl-awd-t002_n1"]}}))
        with mock.patch.object(awd_stack, "WORK", work):
            awd_stack._create_attacker({"teamId": "t001", "attacker": "yl-awd-t001-attacker"})
        saved = json.loads((work / "access.json").read_text())
        self.assertNotIn("t001", saved["yl-awd-t002"])
        self.assertIn("t003", saved["yl-awd-t002"])

    def test_up_attacker_failure_rolls_back_all_teams_and_keeps_cleanup_failures(self):
        repo = self._repo()
        work = Path(self.tmp.name) / "attacker-failure"
        removed = []

        def create(info):
            if info["teamId"] == "t002":
                raise RuntimeError("attacker entry connect failed")

        def remove(info):
            removed.append(info["teamId"])
            if info["teamId"] == "t002":
                raise RuntimeError("attacker cleanup failed")

        with mock.patch.object(awd_stack, "WORK", work), \
                mock.patch.object(awd_stack, "SHADOWNET", repo), \
                mock.patch.object(awd_stack, "_compose", return_value=mock.Mock(
                    returncode=0, stdout="l1-portal\n", stderr="")), \
                mock.patch.object(awd_stack, "_create_attacker", side_effect=create), \
                mock.patch.object(awd_stack, "_remove_attacker", side_effect=remove):
            with self.assertRaisesRegex(RuntimeError, "attacker entry connect failed"):
                awd_stack.up(teams=2, services=["l1-portal"], build=False)
        self.assertEqual(removed, ["t002", "t001"])
        saved = json.loads((work / "stacks.json").read_text())
        self.assertEqual([row["teamId"] for row in saved], ["t002"])
        self.assertEqual(saved[0]["attacker"], "yl-awd-t002-attacker")
        self.assertEqual(saved[0]["status"], "cleanup_failed")

    def test_rebuild_attacker_failure_cleans_partial_container(self):
        manifest = self._saved(attacker="yl-awd-t001-attacker")
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack, "_compose", return_value=mock.Mock(
                    returncode=0, stdout="", stderr="")), \
                mock.patch.object(awd_stack, "_create_attacker", side_effect=RuntimeError("run failed")), \
                mock.patch.object(awd_stack, "_remove_attacker") as remove:
            result = awd_stack.rebuild("t001", build=False)
        self.assertFalse(result["ok"])
        self.assertEqual(remove.call_count, 2)
        self.assertEqual(json.loads(manifest.read_text())[0]["status"], "failed")

    def test_manifest_replace_failure_preserves_previous_content(self):
        manifest = self._saved()
        original = manifest.read_bytes()
        with mock.patch.object(awd_stack, "WORK", Path(self.tmp.name)), \
                mock.patch.object(awd_stack.os, "replace", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                awd_stack._write_manifest([{"teamId": "replacement"}])
        self.assertEqual(manifest.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
