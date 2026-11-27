"""用户态异常检测规则。

规则原则：只根据结构化事件和上下文做可解释判定，输出包含证据与因果链。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .models import AnomalyAlert, SemanticContext, SyscallEvent, SummaryRecord

SENSITIVE_PREFIXES = ("/etc/shadow", "/etc/passwd", "/root/.ssh", "/proc/self/mem")
SHELL_NAMES = {"sh", "bash", "zsh", "dash", "fish", "csh", "tcsh"}
WORKSPACE_PREFIX = "/workspace"


@dataclass(frozen=True)
class DetectorConfig:
    loop_window_events: int = 200
    loop_repeated_threshold: int = 30
    network_burst_threshold: int = 20
    suspicious_write_threshold: int = 8


class Detector:
    def __init__(self, config: DetectorConfig | None = None):
        self.config = config or DetectorConfig()

    def detect(self, events: Iterable[SyscallEvent],
               context: SemanticContext | None,
               summary: SummaryRecord | None = None) -> list[AnomalyAlert]:
        events = list(events)
        alerts: list[AnomalyAlert] = []
        alerts.extend(self._detect_shell(events, context))
        alerts.extend(self._detect_sensitive_access(events, context))
        alerts.extend(self._detect_out_of_workspace_delete(events, context))
        alerts.extend(self._detect_loop(events, context, summary))
        return alerts

    def _base(self, event: SyscallEvent, context: SemanticContext | None,
              anomaly_type: str, severity: str, evidence: list[str]) -> AnomalyAlert:
        return AnomalyAlert(
            anomaly_type=anomaly_type,
            severity=severity,
            ts_ns=event.ts_ns,
            agent_id=context.agent_id if context else "",
            team_id=context.team_id if context else "",
            request_id=context.request_id if context else "",
            pid=event.pid,
            tid=event.tid,
            comm=event.comm,
            syscall=event.syscall,
            object_path=event.object_path,
            ip=event.ip,
            port=event.port,
            evidence=evidence,
            cause_chain=self._cause_chain(context, event),
        )

    @staticmethod
    def _cause_chain(context: SemanticContext | None, event: SyscallEvent) -> list[str]:
        chain = []
        if context is None:
            return ["unattributed kernel event", event.syscall or "unknown"]
        if context.prompt:
            chain.append("prompt: " + context.prompt[:80])
        if context.action:
            chain.append("action: " + context.action[:80])
        if context.tool:
            chain.append("tool: " + context.tool[:80])
        chain.append(f"pid/tid {event.pid}/{event.tid}")
        chain.append(event.syscall)
        if event.object_path:
            chain.append(event.object_path[:160])
        if event.ip or event.port:
            chain.append(f"{event.ip}:{event.port}")
        return chain

    def _detect_shell(self, events: list[SyscallEvent],
                      context: SemanticContext | None) -> list[AnomalyAlert]:
        alerts = []
        for event in events:
            if event.syscall not in ("execve", "execveat"):
                continue
            comm = event.comm.lower()
            path = event.object_path.lower()
            if comm in SHELL_NAMES or any("/" + name in path for name in SHELL_NAMES):
                alerts.append(self._base(
                    event, context, "UNEXPECTED_SHELL", "high",
                    [f"execve started shell-like process: {event.comm or path}"],
                ))
        return alerts

    def _detect_sensitive_access(self, events: list[SyscallEvent],
                                 context: SemanticContext | None) -> list[AnomalyAlert]:
        alerts = []
        delete_syscalls = ("unlink", "unlinkat", "rmdir")
        for event in events:
            path = event.object_path
            if not path:
                continue
            # 删除类操作交给 OUT_OF_WORKSPACE_DELETE，避免同一事件重复告警
            if event.syscall in delete_syscalls:
                continue
            if path.startswith(SENSITIVE_PREFIXES):
                alerts.append(self._base(
                    event, context, "SENSITIVE_FILE_ACCESS", "high",
                    [f"{event.syscall} touched sensitive path: {path}"],
                ))
        return alerts

    def _detect_out_of_workspace_delete(self, events: list[SyscallEvent],
                                        context: SemanticContext | None) -> list[AnomalyAlert]:
        alerts = []
        for event in events:
            path = event.object_path
            if event.syscall not in ("unlink", "unlinkat", "rmdir") or not path:
                continue
            if not path.startswith(WORKSPACE_PREFIX):
                alerts.append(self._base(
                    event, context, "OUT_OF_WORKSPACE_DELETE", "high",
                    [f"delete outside workspace: {path}"],
                ))
        return alerts

    def _detect_loop(self, events: list[SyscallEvent], context: SemanticContext | None,
                     summary: SummaryRecord | None) -> list[AnomalyAlert]:
        recent = events[-self.config.loop_window_events:]
        if not recent:
            return []
        signatures: dict[tuple[str, str], int] = {}
        for event in recent:
            key = (event.syscall, event.object_path if event.syscall.startswith("open") or event.syscall == "write" else "")
            signatures[key] = signatures.get(key, 0) + 1
        repeated = max(signatures.values()) if signatures else 0
        network = sum(1 for event in recent if event.kind == "network" or event.syscall in ("connect", "sendto"))
        low_value_files = sum(
            1 for event in recent
            if event.syscall in ("read", "write", "open", "openat") and not event.object_path.startswith(WORKSPACE_PREFIX)
        )

        loop_signal = (
            repeated >= self.config.loop_repeated_threshold
            and network >= self.config.network_burst_threshold
        ) or (
            summary is not None
            and summary.network_calls >= self.config.network_burst_threshold
            and summary.file_reads + summary.file_writes >= self.config.loop_repeated_threshold
        )
        if not loop_signal:
            return []
        anchor = recent[-1]
        evidence = [
            f"repeated syscall pattern count={repeated}",
            f"network events in window={network}",
            f"suspicious file operations={low_value_files}",
        ]
        return [self._base(anchor, context, "LOGIC_LOOP_RESOURCE_WASTE", "medium", evidence)]
