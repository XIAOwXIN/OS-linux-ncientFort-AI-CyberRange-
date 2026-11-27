"""ring buffer 读取抽象。

真实实现由用户态加载器注入；离线测试使用文件/内存 reader。
本模块只定义协议，不直接依赖具体 libbpf 绑定。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Iterable, Iterator, Protocol

from .models import SyscallEvent, parse_syscall_event


class EventReader(Protocol):
    def read(self) -> list[SyscallEvent]:
        ...


class FileEventReader:
    """读取 JSONL 事件文件，供离线回放与自测。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def read(self) -> list[SyscallEvent]:
        if not self.path.is_file():
            return []
        events: list[SyscallEvent] = []
        with self.path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(parse_syscall_event(json.loads(line)))
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
        return events


class TailFileReader:
    """增量读取 JSONL：只返回上次读取之后新增的完整行。

    对局内会按每个时辰调用一次 read()，用 FileEventReader 会把整份文件
    反复重读并重复告警，因此真实接入必须记录读取偏移。
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._offset = 0

    def read(self) -> list[SyscallEvent]:
        if not self.path.is_file():
            return []
        events: list[SyscallEvent] = []
        with self.path.open("rb") as handle:
            handle.seek(self._offset)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break          # 半行：等加载器写完再读，避免解析截断的 JSON
                self._offset += len(raw)
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line:
                    continue
                try:
                    events.append(parse_syscall_event(json.loads(line)))
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
        return events


class MemoryEventReader:
    """内存队列 reader，供 collector 测试。"""

    def __init__(self):
        self._items: list[SyscallEvent] = []

    def put(self, event: SyscallEvent) -> None:
        self._items.append(event)

    def put_raw(self, raw: dict) -> None:
        self._items.append(parse_syscall_event(raw))

    def read(self) -> list[SyscallEvent]:
        items = list(self._items)
        self._items.clear()
        return items


class PollingReader:
    """把任意 reader 包装成按固定间隔轮询的迭代器。"""

    def __init__(self, reader: EventReader, interval_sec: float = 0.2,
                 sleeper=None, clock=None):
        self.reader = reader
        self.interval_sec = interval_sec
        self._sleep = sleeper or time.sleep
        self._clock = clock or time.monotonic

    def iterate(self, duration_sec: float | None = None) -> Iterator[list[SyscallEvent]]:
        start = self._clock()
        while True:
            events = self.reader.read()
            if events:
                yield events
            if duration_sec is not None and self._clock() - start >= duration_sec:
                return
            self._sleep(self.interval_sec)
