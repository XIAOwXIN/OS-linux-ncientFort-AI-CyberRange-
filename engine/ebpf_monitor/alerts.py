"""告警上报适配。

不直接依赖裁判核心；通过 EventStore.emit 接口接入现有事件流。
"""

from __future__ import annotations

from typing import Protocol

from .models import AnomalyAlert, SummaryRecord


class EventSink(Protocol):
    def emit(self, tick: int, phase: str, type: str, payload: dict,
             team_id: str | None = None, agent_id: str | None = None,
             request_id: str | None = None):
        ...


class NullSink:
    def emit(self, *args, **kwargs):
        return None


def report_alert(sink: EventSink, alert: AnomalyAlert, tick: int = 0) -> object:
    return sink.emit(
        tick=tick,
        phase="ebpf",
        type="EBPF_ANOMALY",
        payload=alert.to_event_payload(),
        team_id=alert.team_id or None,
        agent_id=alert.agent_id or None,
        request_id=alert.request_id or None,
    )


def report_summary(sink: EventSink, summary: SummaryRecord, tick: int = 0) -> object:
    return sink.emit(
        tick=tick,
        phase="ebpf",
        type="EBPF_SYSCALL_SUMMARY",
        payload=summary.to_dict(),
        team_id=summary.team_id or None,
        agent_id=summary.agent_id or None,
        request_id=None,
    )
