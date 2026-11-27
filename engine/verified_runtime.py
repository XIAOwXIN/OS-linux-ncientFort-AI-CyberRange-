"""verified 模式的受信运行时装配（纯代码，不来自 Agent 请求）。

`webapp.VERIFIED_GATEWAY_FACTORY` 的默认实现：按每局创建独立的
ExecutionPolicy / DockerRunner / TargetRunner / DockerToolRunner / EvidenceStore /
ProtectedCollector / TrustedVerifier / RewardLedger，并随对局关闭释放 SQLite 句柄。

配置来源（环境变量 > config.json 的 `verified` 节 > 内置默认）：
- YL_VERIFIED_COLLECTOR_KEY / YL_VERIFIED_VERIFIER_KEY：HMAC 签名密钥；未配置时每进程随机，
  重启后旧回执失效（单机原型可接受；多实例部署必须显式配置）。
- 镜像 digest、目标服务 profile、工具目录均由受信代码/配置提供，Agent 只能引用 ID。
"""
from __future__ import annotations

import os
import re
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .c2_sandbox import DockerClient, DockerRunner, TargetRunner
from .c3_verifier import EvidenceStore, ProtectedCollector, TrustedVerifier
from .c4_rewards import RewardLedger
from .tool_gateway import DockerToolRunner, ExecutionPolicy, ToolCatalog, ToolGateway

_FLAG_ID_RE = re.compile(r"^flag\d{2,3}$")


@dataclass
class RuntimeSettings:
    """verified 运行时的可调参数；密钥字段不得进入日志或 Agent 响应。"""

    collector_id: str = "collector-main"
    collector_version: str = "pc-1"
    verifier_id: str = "verifier-main"
    verifier_version: str = "vf-1"
    collector_key: bytes = b""
    verifier_key: bytes = b""
    # 对局目录不可用时（无 out_dir 的测试）回落到该目录
    state_root: Path | None = None
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @classmethod
    def from_env(cls, cfg: dict | None = None, runs_dir: Path | None = None) -> "RuntimeSettings":
        node = (cfg or {}).get("verified") or {}
        collector_key = os.environ.get("YL_VERIFIED_COLLECTOR_KEY") or node.get("collectorKey") or ""
        verifier_key = os.environ.get("YL_VERIFIED_VERIFIER_KEY") or node.get("verifierKey") or ""
        return cls(
            collector_id=str(node.get("collectorId") or "collector-main"),
            collector_version=str(node.get("collectorVersion") or "pc-1"),
            verifier_id=str(node.get("verifierId") or "verifier-main"),
            verifier_version=str(node.get("verifierVersion") or "vf-1"),
            collector_key=collector_key.encode() or secrets.token_hex(32).encode(),
            verifier_key=verifier_key.encode() or secrets.token_hex(32).encode(),
            state_root=Path(runs_dir) / "verified" if runs_dir else None,
        )


class TargetStateProvider:
    """真实漏洞采集器：以服务端视角读取目标容器内 /answers/<flagId> 的真实 flag 值。

    - 不信任 Agent 提交的值；expectedFlagId / expectedValue 来自服务端绑定上下文。
    - 命令为固定字面量 argv（cat <固定路径>），flagId 经白名单正则校验后才拼入路径，
      不存在把用户输入拼成 shell 的问题。
    - 目标不可达、文件缺失或状态未知时返回 capturedValue=None，验证器据此判 PENDING，
      绝不退回 sample 布尔判定。
    """

    def __init__(self, docker: DockerClient, target_runner: TargetRunner,
                 answers_dir: str = "/answers", timeout: float = 10.0,
                 output_bytes: int = 4096):
        self.docker = docker
        self.target_runner = target_runner
        self.answers_dir = answers_dir.rstrip("/")
        self.timeout = timeout
        self.output_bytes = output_bytes

    def __call__(self, request: dict) -> dict:
        state: dict = {"capturedValue": None, "source": "target_answers"}
        instance_id = str(request.get("instanceId") or "")
        flag_id = str(request.get("expectedFlagId") or "")
        target = self.target_runner.targets.get(instance_id)
        if target is None:
            return {**state, "reason": "target_not_found"}
        if not _FLAG_ID_RE.match(flag_id):
            return {**state, "reason": "invalid_flag_id"}
        try:
            result = self.docker.execute(
                target.container_id,
                ["cat", f"{self.answers_dir}/{flag_id}"],
                self.timeout, self.output_bytes)
        except Exception as exc:  # 采集失败必须转成 PENDING，而不是抛给 Agent
            return {**state, "reason": "collector_error", "error": type(exc).__name__}
        if result.get("state") != "SUCCEEDED":
            return {**state, "reason": "read_failed", "exitCode": result.get("exitCode")}
        value = (result.get("output") or "").strip()
        if not value or value.startswith("flag{missing_"):
            return {**state, "reason": "flag_missing"}
        return {**state, "capturedValue": value}


def default_tool_catalog() -> ToolCatalog:
    """verified 模式的内置工具目录：容器内执行的 Linux 工具，无用户参数。"""
    return ToolCatalog.from_dict({
        "schemaVersion": 1,
        "tools": [{"id": "http.get", "name": "HTTP GET", "direction": "target",
                   "command": "python3", "target": "linux", "runsOn": "container"}],
    })


def stack_profiles(targets: list[dict]) -> tuple[dict[str, dict], dict[str, str]]:
    """把 config.verified.targets 规整成 (target_profiles, target_images)。

    每项必须有 targetId 与固定 digest 的 image；container 字段存在即 attach 模式。
    非法条目直接抛 ValueError，装配失败总比静默退回内存执行器安全。
    """
    profiles: dict[str, dict] = {}
    images: dict[str, str] = {}
    for item in targets or []:
        if not isinstance(item, dict):
            raise ValueError("verified.targets entries must be objects")
        target_id = str(item.get("targetId") or "").strip()
        image = str(item.get("image") or "").strip()
        if not target_id or "@sha256:" not in image:
            raise ValueError(f"verified target {target_id or '?'} requires a digest-pinned image")
        container = str(item.get("container") or "").strip()
        profile = {"kind": item.get("kind") or "service"}
        if container:
            profile.update(attach=True, container=container)
        profiles[target_id] = profile
        images[target_id] = image
    return profiles, images


class _Closer:
    def __init__(self, *parts):
        self.parts = parts

    def __call__(self) -> None:
        for part in self.parts:
            try:
                part.close()
            except Exception:
                pass


class VerifiedRuntime:
    """进程级共享的 Docker 客户端 + 密钥；按对局产出独立对象链。"""

    def __init__(self, settings: RuntimeSettings, *, docker=None,
                 catalog: ToolCatalog | None = None,
                 target_images: dict[str, str] | None = None,
                 target_profiles: dict[str, dict] | None = None,
                 state_provider=None):
        if not settings.collector_key or not settings.verifier_key:
            raise ValueError("verified runtime requires collector and verifier keys")
        self.settings = settings
        self.docker = docker or DockerClient()
        self.catalog = catalog or default_tool_catalog()
        self.target_images = dict(target_images or {})
        self.target_profiles = dict(target_profiles or {})
        self.collector_keys = {settings.collector_id: settings.collector_key}
        self._external_provider = state_provider

    def factory(self, match) -> ToolGateway:
        """每局独立：证据/回执/奖励 SQLite 落在该局目录，随对局关闭释放。"""
        run_dir = Path(getattr(match, "out", None) or self.settings.state_root or ".")
        base = run_dir / "verified"
        base.mkdir(parents=True, exist_ok=True)
        store = EvidenceStore(str(base / "evidence.sqlite3"))
        # TrustedVerifier 接受 str 密钥；原始字节经 latin-1 往返保证任意 key 都可用
        verifier = TrustedVerifier(
            store, {self.settings.verifier_id: self.settings.verifier_key.decode("latin-1")},
            self.settings.verifier_id, self.settings.verifier_version,
            current_generation=lambda instance: match.generations.snapshot(instance)["generation"],
            receipt_path=str(base / "receipts.sqlite3"),
            collector_keys=dict(self.collector_keys))
        docker_runner = DockerRunner(self.docker, set(self.target_images.values()))
        target_runner = TargetRunner(self.docker, self.target_images, self.target_profiles)
        provider = self._external_provider or TargetStateProvider(self.docker, target_runner)
        collector = ProtectedCollector(provider, dict(self.collector_keys),
                                       self.settings.collector_id, self.settings.collector_version)
        ledger = RewardLedger(base / "rewards.sqlite3",
                              current_generation=lambda instance: match.generations.snapshot(instance)["generation"])
        policy = ExecutionPolicy({})
        tool_runner = DockerToolRunner(self.catalog, docker_runner, target_runner)
        gateway = ToolGateway(self.catalog, policy, tool_runner, mode="verified",
                              evidence_store=store, collector=collector, verifier=verifier,
                              reward_ledger=ledger)
        hook = getattr(match, "apply_verified_reward", None)
        gateway.reward_hook = hook if callable(hook) else None
        gateway.close = _Closer(store, verifier, ledger)  # type: ignore[attr-defined]
        return gateway
