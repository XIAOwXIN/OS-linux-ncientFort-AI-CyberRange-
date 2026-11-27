"""滑动窗口聚合，用于高频调用与资源浪费判定。"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Iterable

from .models import SemanticContext, SummaryRecord, SyscallEvent


class Aggregator:
    def __init__(self, window_sec: float = 5.0, max_events: int = 10000):
        self.window_sec = window_sec
        self.max_events = max_events
        self._events: deque[tuple[int, SyscallEvent]] = deque()

    def add(self, event: SyscallEvent) -> None:
        now = time.time_ns()
        self._events.append((now, event))
        self._evict(now)

    def extend(self, events: Iterable[SyscallEvent]) -> None:
        for event in events:
            self.add(event)

    def _evict(self, now: int | None = None) -> None:
        now = time.time_ns() if now is None else now
        cutoff = now - int(self.window_sec * 1e9)
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()
        while len(self._events) > self.max_events:
            self._events.popleft()

    def events(self) -> list[SyscallEvent]:
        self._evict()
        return [event for _, event in self._events]

    def summary(self, context: SemanticContext | None = None) -> SummaryRecord:
        items = self.events()
        counts: dict[str, int] = defaultdict(int)
        file_reads = 0
        file_writes = 0
        network = 0
        shells = 0
        for event in items:
            counts[event.syscall] += 1
            if event.syscall in ("read", "open", "openat", "pread64"):
                file_reads += 1
            if event.syscall in ("write", "pwrite64", "unlink", "unlinkat"):
                file_writes += 1
            if event.kind == "network" or event.syscall in ("connect", "sendto", "recvfrom"):
                network += 1
            if event.syscall in ("execve", "execveat") and event.comm:
                shells += 1
        now = time.time_ns()
        return SummaryRecord(
            window_start_ns=min((ts for ts, _ in self._events), default=now),
            window_end_ns=now,
            agent_id=context.agent_id if context else "",
            team_id=context.team_id if context else "",
            syscall_counts=dict(counts),
            file_reads=file_reads,
            file_writes=file_writes,
            network_calls=network,
            shell_starts=shells,
            total_events=len(items),
        )
