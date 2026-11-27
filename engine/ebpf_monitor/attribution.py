"""PID/TID/cgroup 到 Agent 语义上下文的归因表。"""

from __future__ import annotations

import threading
from typing import Iterable

from .models import SemanticContext, SyscallEvent


class AttributionTable:
    """内存归因表，支持按 pid/tid/cgroup 查询最近上下文。

    以最近注册优先，避免长跑进程中旧 request 污染新行为。
    """

    def __init__(self, ttl_sec: float = 300.0):
        self.ttl_sec = ttl_sec
        self._lock = threading.Lock()
        self._by_pid: dict[int, SemanticContext] = {}
        self._by_tid: dict[int, SemanticContext] = {}
        self._by_cgroup: dict[int, SemanticContext] = {}
        self._requests: list[SemanticContext] = []

    def register(self, context: SemanticContext) -> None:
        with self._lock:
            self._requests.append(context)
            if context.pid:
                self._by_pid[context.pid] = context
            if context.cgroup_id:
                self._by_cgroup[context.cgroup_id] = context
            self._trim()

    @staticmethod
    def _tid_from_event(event: SyscallEvent) -> int:
        return event.tid or event.pid

    def resolve(self, event: SyscallEvent, now: float | None = None) -> SemanticContext | None:
        import time

        current = time.time() if now is None else now
        with self._lock:
            context = (
                self._by_tid.get(self._tid_from_event(event))
                or self._by_pid.get(event.pid)
                or self._by_cgroup.get(event.cgroup_id)
            )
            if context is None:
                return None
            if current - context.registered_at > self.ttl_sec:
                return None
            return context

    def resolve_many(self, events: Iterable[SyscallEvent], now: float | None = None) -> dict[str, SemanticContext]:
        out: dict[str, SemanticContext] = {}
        for event in events:
            context = self.resolve(event, now=now)
            if context is not None:
                out[context.request_id] = context
        return out

    def _trim(self) -> None:
        max_requests = 1000
        if len(self._requests) > max_requests:
            self._requests = self._requests[-max_requests:]
