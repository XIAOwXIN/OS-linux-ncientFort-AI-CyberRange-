from __future__ import annotations

import unittest
import subprocess
from unittest.mock import patch
from types import SimpleNamespace

from engine.c2_sandbox import DockerClient, DockerRunner, FakeDockerClient, SandboxSpec, TargetRunner


class TestSandboxSpec(unittest.TestCase):
    def test_builds_restricted_docker_arguments(self):
        spec = SandboxSpec(image="registry/test@sha256:abc", container_name="c2-exec-1",
                           command=["curl", "target-1"], memory_bytes=268435456,
                           cpus=1.0, pids_limit=64, output_bytes=1000,
                           network_mode="none")
        args = spec.docker_args()
        self.assertIn("--read-only", args)
        self.assertIn("--cap-drop=ALL", args)
        self.assertIn("--security-opt=no-new-privileges", args)
        self.assertIn("--network=none", args)
        self.assertNotIn("--privileged", args)

    def test_rejects_untrusted_image_and_network(self):
        with self.assertRaises(ValueError):
            SandboxSpec(image="busybox:latest", container_name="x", command=["true"])
        with self.assertRaises(ValueError):
            SandboxSpec(image="registry/test@sha256:abc", container_name="x",
                        command=["true"], network_mode="host")


class TestDockerRunner(unittest.TestCase):
    def setUp(self):
        self.docker = FakeDockerClient()
        self.runner = DockerRunner(self.docker, allowed_images={"registry/test@sha256:abc"})

    def test_submit_poll_and_cancel(self):
        spec = SandboxSpec(image="registry/test@sha256:abc", container_name="c2-exec-1",
                           command=["true"])
        created = self.runner.submit(spec)
        self.assertEqual(created["state"], "RUNNING")
        self.assertTrue(self.runner.poll(created["executionId"])["containerId"])
        cancelled = self.runner.cancel(created["executionId"])
        self.assertEqual(cancelled["state"], "CANCELLED")
        self.assertTrue(self.docker.removed)

    def test_rejects_untrusted_image(self):
        spec = SandboxSpec(image="registry/other@sha256:def", container_name="c2-exec-2",
                           command=["true"])
        with self.assertRaises(PermissionError):
            self.runner.submit(spec)

    def test_cleanup_failure_is_visible(self):
        self.docker.fail_remove = True
        spec = SandboxSpec(image="registry/test@sha256:abc", container_name="c2-exec-3",
                           command=["true"])
        created = self.runner.submit(spec)
        result = self.runner.cancel(created["executionId"])
        self.assertEqual(result["state"], "CLEANUP_FAILED")


class TestTargetRunner(unittest.TestCase):
    def test_target_instance_has_generation_and_can_reset(self):
        docker = FakeDockerClient()
        runner = TargetRunner(docker, {"target-1": "registry/target@sha256:abc"})
        first = runner.create("t001", "ins-1", "target-1", 1)
        second = runner.reset("ins-1", 2)
        self.assertEqual(first["generation"], 1)
        self.assertEqual(second["generation"], 2)
        self.assertTrue(runner.destroy("ins-1"))


class TestLifecycleRegression(unittest.TestCase):
    def test_cancel_cleanup_can_retry(self):
        docker = FakeDockerClient()
        runner = DockerRunner(docker, {"x@sha256:a"})
        record = runner.submit(SandboxSpec("x@sha256:a", "x", ["true"]))
        docker.fail_remove = True
        self.assertEqual(runner.cancel(record["executionId"])["state"], "CLEANUP_FAILED")
        docker.fail_remove = False
        self.assertEqual(runner.cancel(record["executionId"])["state"], "CANCELLED")

    def test_target_binding_running_and_keepalive(self):
        docker = FakeDockerClient()
        runner = TargetRunner(docker, {"a": "x@sha256:a", "b": "x@sha256:a"})
        target = runner.create("team", "ins", "a", 1)
        self.assertNotEqual(docker.containers[target["containerId"]]["spec"].command, ["/bin/sh"])
        with self.assertRaises(ValueError):
            runner.create("team", "ins", "b", 1)
        docker.stop(target["containerId"])
        with self.assertRaises(RuntimeError):
            runner.create("team", "ins", "a", 1)

    def test_failed_reset_does_not_publish_new_generation(self):
        docker = FakeDockerClient()
        runner = TargetRunner(docker, {"a": "x@sha256:a"})
        runner.create("team", "ins", "a", 1)
        with patch.object(docker, "run", side_effect=RuntimeError("unavailable")):
            with self.assertRaises(RuntimeError):
                runner.reset("ins", 2)
        self.assertEqual(runner.targets["ins"].generation, 1)
        with self.assertRaises(RuntimeError):
            runner.create("team", "ins", "a", 1)

    def test_startup_must_confirm_running(self):
        docker = FakeDockerClient()
        runner = TargetRunner(docker, {"a": "x@sha256:a"})
        with patch.object(docker, "inspect", return_value={"state": "STOPPED"}):
            with self.assertRaises(RuntimeError):
                runner.create("team", "ins", "a", 1)
        self.assertFalse(docker.containers)

    def test_exec_timeout_removes_container_and_confirms(self):
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            self.assertGreater(kwargs.get("timeout", 0), 0)
            if args[1] == "exec":
                raise subprocess.TimeoutExpired(args, 1)
            if args[1] == "inspect":
                return SimpleNamespace(returncode=0, stdout="[]", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch("engine.c2_sandbox.subprocess.run", side_effect=run):
            result = DockerClient().execute("owned", ["check"], 1, 100)
        self.assertEqual(result["state"], "TIMEOUT")
        self.assertIn(["docker", "rm", "-f", "owned"], calls)
        self.assertIn(["docker", "inspect", "owned"], calls)

    def test_exec_timeout_cleanup_failure_is_visible(self):
        with patch("engine.c2_sandbox.subprocess.run", side_effect=[
                subprocess.TimeoutExpired("exec", 1),
                SimpleNamespace(returncode=1, stderr="denied", stdout="")]):
            result = DockerClient().execute("owned", ["check"], 1, 100)
        self.assertEqual(result["state"], "CLEANUP_FAILED")

    def test_inspect_parses_running_state(self):
        with patch("engine.c2_sandbox.subprocess.run", return_value=SimpleNamespace(
                stdout='[{"State":{"Running":true}}]', returncode=0)):
            self.assertEqual(DockerClient().inspect("owned")["state"], "RUNNING")

    def test_remove_accepts_lowercase_missing_object(self):
        with patch("engine.c2_sandbox.subprocess.run", side_effect=[
                SimpleNamespace(returncode=1, stdout="", stderr="error: no such container: owned"),
                SimpleNamespace(returncode=1, stdout="[]", stderr="error: no such object: owned")]):
            DockerClient().remove("owned")


if __name__ == "__main__":
    unittest.main()
