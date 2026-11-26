"""真实 Docker 验证：修复后的 L1 镜像能在加固参数下以非 root 启动。

风险：
1. 镜像内 /srv/shared 权限矛盾导致非 root 导入失败。
2. 服务运行时写 /tmp/keys，--read-only 下 OSError 退出。

失败响应：检查 services/*/Dockerfile 的 chown/USER 是否统一为 appuser，
以及 TargetRunner service profile 是否挂 /tmp tmpfs。
不得用 --user 0 或关闭 read_only 绕过。
"""
import subprocess
import sys
import time
import unittest

sys.path.insert(0, r"e:\大创")

from engine.c2_sandbox import DockerClient, TargetRunner  # noqa: E402

# 服务 -> (镜像 ref, 容器内健康检查端口)
SERVICES = [
    ("flag-broker", "shadownet-slice-flag-broker:latest", 8100),
    ("l1-portal", "shadownet-slice-l1-portal:latest", 8000),
    ("l1-jump", "shadownet-slice-l1-jump:latest", 8000),
    ("l1-sso", "shadownet-slice-l1-sso:latest", 8000),
    ("l1-sso-docs", "shadownet-slice-l1-sso-docs:latest", 8000),
]


def _digest(ref):
    out = subprocess.run(["docker", "image", "inspect", ref, "--format",
                          "{{index .RepoDigests 0}}"],
                         capture_output=True, text=True, timeout=20)
    return out.stdout.strip() if out.returncode == 0 else ""


class RebuiltImageHardenedStartupTest(unittest.TestCase):
    """每个修复后的镜像都必须在 read-only + cap-drop ALL 下以非 root 存活。"""

    def test_all_rebuilt_services_start_hardened(self):
        images, ports = {}, {}
        for name, ref, port in SERVICES:
            digest = _digest(ref)
            if digest:
                images[name] = digest
                ports[name] = port
        runner = TargetRunner(DockerClient(), images,
                              target_profiles={n: {"kind": "service"} for n in images})
        failures = []
        try:
            for name in images:
                instance = f"verify-{name}"
                try:
                    runner.create("verify-team", instance, name, 1)
                    time.sleep(3)
                    container = runner.targets[instance].container_id
                    state = runner.docker.inspect(container)["state"]
                    uid = subprocess.run(
                        ["docker", "exec", container, "id", "-u"],
                        capture_output=True, text=True, timeout=15).stdout.strip()
                    probe = subprocess.run(
                        ["docker", "exec", container, "python3", "-c",
                         f"import urllib.request;"
                         f"print(urllib.request.urlopen("
                         f"'http://127.0.0.1:{ports[name]}/healthz',"
                         f"timeout=3).status)"],
                        capture_output=True, text=True, timeout=20)
                    healthy = probe.returncode == 0 and probe.stdout.strip() == "200"
                    if state != "RUNNING" or not healthy or uid == "0":
                        failures.append(
                            f"{name}: state={state} uid={uid or '?'} "
                            f"healthz={healthy} err={probe.stderr.strip()[:100]}")
                finally:
                    try:
                        runner.destroy(instance)
                    except KeyError:
                        pass
        finally:
            for instance in list(runner.targets):
                try:
                    runner.destroy(instance)
                except Exception:
                    pass

        self.assertFalse(failures, "加固启动失败: " + " | ".join(failures))


if __name__ == "__main__":
    unittest.main()
