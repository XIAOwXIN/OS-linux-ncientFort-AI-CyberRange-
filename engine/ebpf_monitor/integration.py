"""把监测层接入对局主流程。

只做两件事：把 Agent 行动的语义上下文注册进归因表，把内核事件转成的告警
写进对局的 EventStore。内核事件由加载器写入 JSONL，本模块增量读取，
因此不依赖 libbpf 绑定，也不改动裁判核心。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from .attribution import AttributionTable
from .collector import Collector
from .models import AnomalyAlert, SemanticContext
from .reader import EventReader, TailFileReader


class EventStoreSink:
    """告警写入对局事件流，与裁判事件共用同一条 seq 序列与同一份 events.jsonl。"""

    def __init__(self, store):
        self.store = store

    def emit(self, tick: int, phase: str, type: str, payload: dict,
             team_id: str | None = None, agent_id: str | None = None,
             request_id: str | None = None):
        return self.store.emit(tick, phase, type, payload,
                               team_id=team_id, agent_id=agent_id, request_id=request_id)


def resolve_cgroup_id(container_id: str, root: str | os.PathLike = "/sys/fs/cgroup") -> int:
    """容器 cgroup 目录的 inode 即 bpf_get_current_cgroup_id() 的返回值。

    只在 Linux 宿主上有意义；找不到时返回 0，归因表会跳过该上下文，
    而不是把内核事件挂到无关 Agent 头上。
    """
    if not container_id:
        return 0
    base = Path(root)
    if not base.is_dir():
        return 0
    keys = {container_id, container_id[:12]}
    for dirpath, dirnames, _ in os.walk(base):
        for name in dirnames:
            if any(key in name for key in keys):
                try:
                    return os.stat(os.path.join(dirpath, name)).st_ino
                except OSError:
                    return 0
    return 0


class MatchMonitor:
    """一场对局一个实例；webapp 多线程路由会并发调用，因此 pump 加锁。"""

    def __init__(self, store, reader: EventReader, ttl_sec: float = 300.0):
        self.attribution = AttributionTable(ttl_sec=ttl_sec)
        self.collector = Collector(reader=reader, sink=EventStoreSink(store),
                                   attribution=self.attribution)
        self._lock = threading.Lock()
        self._cgroups: dict[str, int] = {}

    def register(self, *, request_id: str, agent_id: str, team_id: str,
                 action: str = "", tool: str = "", prompt: str = "",
                 pid: int = 0, cgroup_id: int = 0) -> bool:
        """注册一次 Agent 行动的上下文；没有内核可定位的键时不注册。"""
        if not pid and not cgroup_id:
            return False
        self.attribution.register(SemanticContext(
            request_id=request_id, agent_id=agent_id, team_id=team_id,
            prompt=prompt, action=action, tool=tool,
            pid=int(pid or 0), cgroup_id=int(cgroup_id or 0)))
        return True

    def cgroup_for(self, container_id: str) -> int:
        """容器 id 到 cgroup id 的解析结果缓存：同一容器只扫一次 cgroup 树。"""
        if not container_id:
            return 0
        cached = self._cgroups.get(container_id)
        if cached is not None:
            return cached
        value = resolve_cgroup_id(container_id)
        if value:
            self._cgroups[container_id] = value
        return value

    def pump(self, tick: int) -> list[AnomalyAlert]:
        """把上次 pump 之后新增的内核事件转成告警并写入事件流。"""
        with self._lock:
            return self.collector.process(tick=tick, emit_summary=True)


def build_monitor(store, events_path: str | os.PathLike | None = None) -> MatchMonitor | None:
    """按事件路径构造监测层；路径为空时返回 None，即监测层保持关闭。"""
    path = str(events_path or "")
    if not path:
        return None
    return MatchMonitor(store, TailFileReader(path))