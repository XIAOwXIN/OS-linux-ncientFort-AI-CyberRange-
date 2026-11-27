"""用户态采集器：读取内核事件、归因、聚合、检测、上报。"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .aggregator import Aggregator
from .alerts import EventSink, NullSink, report_alert, report_summary
from .attribution import AttributionTable
from .detectors import Detector, DetectorConfig
from .models import AnomalyAlert, SemanticContext, SyscallEvent
from .reader import EventReader


@dataclass
class CollectorStats:
    processed: int = 0
    attributed: int = 0
    alerts: int = 0


class Collector:
    def __init__(self, reader: EventReader, sink: EventSink | None = None,
                 attribution: AttributionTable | None = None,
                 aggregator: Aggregator | None = None,
                 detector: Detector | None = None):
        self.reader = reader
        self.sink = sink or NullSink()
        self.attribution = attribution or AttributionTable()
        self.aggregator = aggregator or Aggregator()
        self.detector = detector or Detector(DetectorConfig())
        self.stats = CollectorStats()

    def register_context(self, context: SemanticContext) -> None:
        self.attribution.register(context)

    def process(self, tick: int = 0, emit_summary: bool = False) -> list[AnomalyAlert]:
        events = self.reader.read()
        self.stats.processed += len(events)
        if not events:
            return []

        self.aggregator.extend(events)
        grouped: dict[str, list[SyscallEvent]] = {}
        contexts: dict[str, SemanticContext] = {}
        for event in events:
            context = self.attribution.resolve(event)
            key = context.request_id if context else "unattributed"
            grouped.setdefault(key, []).append(event)
            if context is not None:
                contexts[key] = context
                self.stats.attributed += 1

        alerts: list[AnomalyAlert] = []
        for key, group in grouped.items():
            context = contexts.get(key)
            summary = None
            if emit_summary and context is not None:
                summary = self.aggregator.summary(context)
                report_summary(self.sink, summary, tick=tick)
            detected = self.detector.detect(group, context, summary)
            for alert in detected:
                report_alert(self.sink, alert, tick=tick)
                alerts.append(alert)
        self.stats.alerts += len(alerts)
        return alerts

    def run_once(self, tick: int = 0) -> list[AnomalyAlert]:
        return self.process(tick=tick)

    def run_for(self, duration_sec: float, tick: int = 0,
                interval_sec: float = 0.2) -> list[AnomalyAlert]:
        """阻塞运行指定时长，用于真实采集进程。"""
        end = time.monotonic() + duration_sec
        all_alerts: list[AnomalyAlert] = []
        while time.monotonic() < end:
            all_alerts.extend(self.process(tick=tick))
            time.sleep(interval_sec)
        return all_alerts
