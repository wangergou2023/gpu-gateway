"""事件日志（内存环形缓冲）。"""

from __future__ import annotations

import time
from typing import Any


class EventLog:
    def __init__(self, limit: int = 200):
        self._limit = limit
        self._seq = 1000
        self._items: list[dict[str, Any]] = []

    def add(
        self,
        level: str,
        service: str,
        message: str,
        duration_ms: int | None = None,
        switch: bool = False,
    ) -> dict[str, Any]:
        self._seq += 1
        item = {
            "id": self._seq,
            "ts": int(time.time() * 1000),
            "level": level,
            "service": service,
            "message": message,
        }
        if duration_ms is not None:
            item["durationMs"] = duration_ms
        if switch:
            item["switch"] = True
        self._items.insert(0, item)
        del self._items[self._limit :]
        return item

    def snapshot(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._items]
