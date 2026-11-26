"""Event bus interno (síncrono, em processo).

Os módulos publicam `Signal`; os subscritores (armazenamento, scoring, alertas) recebem-nos por ordem.
Uma falha num subscritor é registada e não impede os restantes.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Callable

from radar.core.logging import get_logger
from radar.core.signal import Signal

log = get_logger("bus")
Handler = Callable[[list[Signal]], None]


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, handler: Handler, topic: str = "signals") -> None:
        self._subs[topic].append(handler)

    def publish(self, signals: list[Signal], topic: str = "signals") -> None:
        if not signals:
            return
        for h in self._subs[topic]:
            try:
                h(signals)
            except Exception as exc:  # noqa: BLE001
                log.error("subscriber_failed", handler=getattr(h, "__qualname__", str(h)), error=str(exc))
