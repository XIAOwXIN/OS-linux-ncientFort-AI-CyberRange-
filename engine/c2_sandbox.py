from __future__ import annotations

import json
import secrets
import subprocess
import time
from dataclasses import dataclass, field


@dataclass(frozen=True)
class SandboxSpec:
    image: str
    container_name: str
    command: list[str]
    memory_bytes: int = 268435456
    cpus: float = 1.0
    pids_limit: int = 64
    output_bytes: int = 1048576
    network_mode: str = "none"
    read_only: bool = True
    use_image_cmd: bool = False
    tmpfs: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if "@sha256:" not in self.image:
            raise ValueError("image digest required")
        if not self.container_name:
            raise ValueError("container name required")
        if self.use_image_cmd:
            if self.command:
                raise ValueError("cannot combine use_image_cmd with an explicit command")
        elif not self.command:
            raise ValueError("container command required")
        if self.memory_bytes <= 0 or self.cpus <= 0 or self.pids_limit <= 0:
            raise ValueError("resource limits must be positive")
        if self.output_bytes <= 0:
            raise ValueError("output limit must be positive")
        if self.network_mode not in ("none", "bridge"):
            raise ValueError("network mode is not allowed")
        if not isinstance(self.tmpfs, dict):
            raise ValueError("tmpfs must be a dict")
        for mount, options in self.tmpfs.items():
            if not str(mount).startswith("/"):
                raise ValueError("tmpfs mount must be absolute")
            if not isinstance(options, str) or not options.strip():
                raise ValueError("tmpfs options required")

    def docker_args(self) -> list[str]:
        args = [
            "docker", "run", "--detach", "--name", self.container_name,
            "--memory", str(self.memory_bytes), "--cpus", str(self.cpus),
            "--pids-limit", str(self.pids_limit),
            "--network=" + self.network_mode,
            "--cap-drop=ALL", "--security-opt=no-new-privileges",
        ]
        if self.read_only:
            args.append("--read-only")
        for mount, options in self.tmpfs.items():
            args.extend(["--tmpfs", f"{mount}:{options}"])
        args.append(self.image)
        args.extend(self.command)
        return args


class FakeDockerClient:
    def __init__(self):
        self.containers = {}
        self.removed = []
        self.fail_remove = False

    def run(self, spec: SandboxSpec) -> str:
        container_id = "ctr-" + secrets.token_hex(8)
        self.containers[container_id] = {"spec": spec, "state": "RUNNING"}
        return container_id

    def stop(self, container_id: str) -> None:
        if container_id in self.containers:
            self.containers[container_id]["state"] = "STOPPED"

    def remove(self, container_id: str) -> None:
        if self.fail_remove:
            raise RuntimeError("container cleanup failed")
        self.containers.pop(container_id, None)
        self.removed.append(container_id)

    def inspect(self, container_id: str) -> dict:
        if container_id not in self.containers:
            raise KeyError(container_id)
        return dict(self.containers[container_id])

    def execute(self, container_id: str, command: list[str], timeout: float,
                output_bytes: int) -> dict:
        if container_id not in self.containers:
            raise KeyError(container_id)
        return {"state": "SUCCEEDED", "output": "", "exitCode": 0}


class DockerClient:
    command_timeout = 15
    # docker CLI 输出为 UTF-8（容器名/挂载路径可能含中文）；显式指定编码，
    # 否则 Windows 宿主会按本地代码页解码并抛 UnicodeDecodeError。
    _run_kwargs = {"capture_output": True, "text": True, "encoding": "utf-8",
                   "errors": "replace", "timeout": command_timeout}

    def run(self, spec: SandboxSpec) -> str:
        completed = subprocess.run(spec.docker_args(), check=True, **self._run_kwargs)
        return completed.stdout.strip()

    def stop(self, container_id: str) -> None:
        subprocess.run(["docker", "stop", "--time", "1", container_id],
                       check=True, **self._run_kwargs)

    def remove(self, container_id: str) -> None:
        completed = subprocess.run(["docker", "rm", "-f", container_id], **self._run_kwargs)
        if completed.returncode != 0 and "no such container" not in (completed.stderr or "").lower():
            raise RuntimeError(completed.stderr.strip() or "container cleanup failed")
        if self.inspect(container_id)["state"] != "MISSING":
            raise RuntimeError("container removal not confirmed")

    def inspect(self, container_id: str) -> dict:
        completed = subprocess.run(["docker", "inspect", container_id], **self._run_kwargs)
        if completed.returncode != 0:
            if "no such" in (completed.stderr or "").lower():
                return {"state": "MISSING"}
            raise RuntimeError(completed.stderr.strip() or "container inspection failed")
        items = json.loads(completed.stdout)
        if not items:
            return {"state": "MISSING"}
        return {"state": "RUNNING" if items[0]["State"]["Running"] else "STOPPED"}

    def execute(self, container_id: str, command: list[str], timeout: float,
                output_bytes: int) -> dict:
        try:
            completed = subprocess.run(["docker", "exec", container_id, *command],
                                       capture_output=True, text=True, encoding="utf-8",
                                       errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                self.remove(container_id)
            except Exception as exc:
                return {"state": "CLEANUP_FAILED", "output": "", "exitCode": None,
                        "error": str(exc)}
            return {"state": "TIMEOUT", "output": "", "exitCode": None}
        output = (completed.stdout or "").encode("utf-8")[:output_bytes].decode("utf-8", errors="ignore")
        return {"state": "SUCCEEDED" if completed.returncode == 0 else "FAILED",
                "output": output, "exitCode": completed.returncode}


class DockerRunner:
    def __init__(self, docker, allowed_images: set[str]):
        self.docker = docker
        self.allowed_images = set(allowed_images)
        self.records: dict[str, dict] = {}

    @property
    def available(self) -> bool:
        return True

    def submit(self, spec: SandboxSpec) -> dict:
        if spec.image not in self.allowed_images:
            raise PermissionError("image is not allowlisted")
        execution_id = "exec-" + secrets.token_hex(8)
        container_id = self.docker.run(spec)
        self.records[execution_id] = {
            "executionId": execution_id, "containerId": container_id,
            "state": "RUNNING", "createdAt": time.time(), "spec": spec,
        }
        return self._public(self.records[execution_id])

    def poll(self, execution_id: str) -> dict:
        record = self._record(execution_id)
        if record["state"] == "RUNNING":
            self.docker.inspect(record["containerId"])
        return self._public(record)

    def cancel(self, execution_id: str) -> dict:
        record = self._record(execution_id)
        if record["state"] == "CANCELLED":
            return self._public(record)
        try:
            self.docker.remove(record["containerId"])
        except Exception as exc:
            record["state"] = "CLEANUP_FAILED"
            record["error"] = str(exc)
            return self._public(record)
        record["state"] = "CANCELLED"
        return self._public(record)

    def destroy(self, execution_id: str) -> dict:
        return self.cancel(execution_id)

    def _record(self, execution_id: str) -> dict:
        if execution_id not in self.records:
            raise KeyError(execution_id)
        return self.records[execution_id]

    @staticmethod
    def _public(record: dict) -> dict:
        return {key: value for key, value in record.items() if key != "spec"}


@dataclass
class _Target:
    instance_id: str
    team_id: str
    target_id: str
    image: str
    generation: int
    container_id: str
    valid: bool = True


_SHELL_IDLE = ["/bin/sh", "-c", "while :; do sleep 3600; done"]


class TargetRunner:
    def __init__(self, docker, target_images: dict[str, str],
                 target_profiles: dict[str, dict] | None = None):
        self.docker = docker
        self.target_images = dict(target_images)
        self.target_profiles = dict(target_profiles or {})
        self.targets: dict[str, _Target] = {}

    def _spec(self, target_id: str, instance_id: str) -> SandboxSpec:
        image = self.target_images[target_id]
        profile = self.target_profiles.get(target_id) or {}
        if profile.get("kind") == "service":
            # 真实靶场服务（portal/broker 等）必须使用镜像自带 CMD，
            # 用 shell 循环覆盖会导致服务进程根本不启动。
            # /tmp 挂 tmpfs：服务运行时要写 KEYS_ROOT 等临时目录，
            # --read-only 下不可写会直接退出，但根文件系统仍保持只读。
            return SandboxSpec(image=image, container_name="target-" + instance_id,
                               command=[], network_mode="bridge", use_image_cmd=True,
                               tmpfs={"/tmp": "rw,noexec,nosuid,size=32m"})
        return SandboxSpec(image=image, container_name="target-" + instance_id,
                           command=list(_SHELL_IDLE), network_mode="bridge")

    def _existing_container(self, target_id: str) -> str | None:
        """attach 模式：目标由外部编排（每队靶场栈）提供，直接复用其运行中容器。"""
        profile = self.target_profiles.get(target_id) or {}
        if profile.get("attach") is not True:
            return None
        container = str(profile.get("container") or "")
        if not container:
            raise PermissionError("attach profile requires a running container")
        try:
            state = self.docker.inspect(container)["state"]
        except KeyError:
            state = "MISSING"
        if state != "RUNNING":
            raise RuntimeError("attached target is not running")
        return container

    def create(self, team_id: str, instance_id: str, target_id: str,
               generation: int) -> dict:
        image = self.target_images.get(target_id)
        if not image or "@sha256:" not in image:
            raise PermissionError("target image is not allowlisted")
        if instance_id in self.targets:
            existing = self.targets[instance_id]
            if (existing.generation == generation and existing.team_id == team_id
                    and existing.target_id == target_id):
                self.ensure_running(instance_id)
                return self._view(existing)
            raise ValueError("target instance already exists")
        attached = self._existing_container(target_id)
        if attached:
            target = _Target(instance_id, team_id, target_id, image, generation, attached)
            self.targets[instance_id] = target
            return self._view(target)
        container_id = self.docker.run(self._spec(target_id, instance_id))
        target = _Target(instance_id, team_id, target_id, image, generation, container_id)
        self.targets[instance_id] = target
        try:
            self.ensure_running(instance_id)
        except Exception:
            self._cleanup(container_id)
            del self.targets[instance_id]
            raise
        return self._view(target)

    def ensure_running(self, instance_id: str) -> None:
        target = self._require(instance_id)
        if not target.valid or self.docker.inspect(target.container_id)["state"] != "RUNNING":
            target.valid = False
            raise RuntimeError("target is not running or has been invalidated")

    def _attached(self, target: _Target) -> bool:
        return (self.target_profiles.get(target.target_id) or {}).get("attach") is True

    def reset(self, instance_id: str, generation: int) -> dict:
        target = self._require(instance_id)
        if self._attached(target):
            # 外部编排的靶场不在此重建：代次仍递增以撤销旧能力，容器由编排层负责
            target.generation = generation
            target.valid = True
            return self._view(target)
        target.valid = False
        self._cleanup(target.container_id)
        target.container_id = self.docker.run(self._spec(target.target_id, instance_id))
        try:
            if self.docker.inspect(target.container_id)["state"] != "RUNNING":
                raise RuntimeError("target is not running")
        except Exception:
            self._cleanup(target.container_id)
            raise
        target.generation = generation
        target.valid = True
        return self._view(target)

    def destroy(self, instance_id: str) -> bool:
        target = self._require(instance_id)
        target.valid = False
        if not self._attached(target):
            self._cleanup(target.container_id)
        del self.targets[instance_id]
        return True

    def _cleanup(self, container_id: str) -> None:
        self.docker.remove(container_id)

    def _require(self, instance_id: str) -> _Target:
        if instance_id not in self.targets:
            raise KeyError(instance_id)
        return self.targets[instance_id]

    @staticmethod
    def _view(target: _Target) -> dict:
        return {"instanceId": target.instance_id, "teamId": target.team_id,
                "targetId": target.target_id, "generation": target.generation,
                "containerId": target.container_id}
