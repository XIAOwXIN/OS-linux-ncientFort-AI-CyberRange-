"""事件存储：append-only JSONL，seq 全局递增。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, asdict
from pathlib import Path


@dataclass
class Event:
    seq: int
    tick: int
    phase: str
    type: str
    payload: dict
    team_id: str | None = None
    agent_id: str | None = None
    request_id: str | None = None
    event_id: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)


class EventStore:
    def __init__(self, path: str | Path | None = None):
        self._seq = 0
        self.events: list[Event] = []
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")
            self._fh = self.path.open("a", encoding="utf-8")
        else:
            self._fh = None

    def emit(self, tick: int, phase: str, type: str, payload: dict,
             team_id: str | None = None, agent_id: str | None = None,
             request_id: str | None = None) -> Event:
        self._seq += 1
        ev = Event(
            seq=self._seq, tick=tick, phase=phase, type=type, payload=payload,
            team_id=team_id, agent_id=agent_id, request_id=request_id,
            event_id=f"e_{self._seq:06d}",
        )
        self.events.append(ev)
        if self._fh:
            self._fh.write(ev.to_json() + "\n")
            # 实时刷新：/agent/state 轮询与沙盘事件流依赖逐行读盘，
            # 文本模式默认带缓冲，不 flush 会让最新事件迟迟不可见。
            self._fh.flush()
        return ev

    def digest(self) -> str:
        h = hashlib.sha256()
        for ev in self.events:
            h.update(ev.to_json().encode("utf-8"))
        return h.hexdigest()

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None
