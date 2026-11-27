"""eBPF 监测事件模型与告警结构。

所有字段使用 JSON 可序列化类型，便于接入 EventStore.emit()。
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class SyscallEvent:
    """用户态解析后的单次内核事件。"""

    ts_ns: int
    pid: int
    tid: int
    cpu: int
    kind: str
    syscall: str
    object_path: str = ""
    ip: str = ""
    port: int = 0
    ret: int = 0
    cgroup_id: int = 0
    comm: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class SemanticContext:
    """Agent 上层语义上下文，用于跨层归因。"""

    request_id: str
    agent_id: str
    team_id: str
    prompt: str = ""
    action: str = ""
    tool: str = ""
    pid: int = 0
    cgroup_id: int = 0
    registered_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class AnomalyAlert:
    """告警事件，可直接作为 EventStore payload。"""

    anomaly_type: str
    severity: str
    ts_ns: int
    agent_id: str
    team_id: str
    request_id: str
    pid: int
    tid: int
    comm: str
    syscall: str
    object_path: str
    ip: str
    port: int
    evidence: list[str] = field(default_factory=list)
    cause_chain: list[str] = field(default_factory=list)

    def to_event_payload(self) -> dict:
        data = asdict(self)
        data["kind"] = "anomaly"
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_event_payload(), ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class SummaryRecord:
    """聚合窗口内的统计摘要。"""

    window_start_ns: int
    window_end_ns: int
    agent_id: str
    team_id: str
    syscall_counts: dict[str, int]
    file_reads: int
    file_writes: int
    network_calls: int
    shell_starts: int
    total_events: int

    def to_dict(self) -> dict:
        return asdict(self)


KIND_PROCESS = 1
KIND_FILE = 2
KIND_NETWORK = 3

_KIND_NAMES = {KIND_PROCESS: "process", KIND_FILE: "file", KIND_NETWORK: "network"}


def normalize_kind(value: Any) -> str:
    """把内核态数字 kind 或字符串 kind 统一成 process/file/network。"""
    if isinstance(value, str):
        text = value.strip().lower()
        if text.isdigit():
            return _KIND_NAMES.get(int(text), "syscall")
        return text or "syscall"
    try:
        return _KIND_NAMES.get(int(value), "syscall")
    except (TypeError, ValueError):
        return "syscall"


def parse_syscall_event(raw: dict[str, Any]) -> SyscallEvent:
    """解析 ring buffer JSON 行，缺字段使用安全默认值。"""
    return SyscallEvent(
        ts_ns=int(raw.get("ts_ns") or 0),
        pid=int(raw.get("pid") or 0),
        tid=int(raw.get("tid") or 0),
        cpu=int(raw.get("cpu") or 0),
        kind=normalize_kind(raw.get("kind")),
        syscall=str(raw.get("syscall") or ""),
        object_path=str(raw.get("object_path") or ""),
        ip=str(raw.get("ip") or ""),
        port=int(raw.get("port") or 0),
        ret=int(raw.get("ret") or 0),
        cgroup_id=int(raw.get("cgroup_id") or 0),
        comm=str(raw.get("comm") or ""),
    )
