"""Long-running notification dispatcher worker loop with graceful shutdown."""

from __future__ import annotations

from collections.abc import Callable
import threading

import httpx
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from .dispatcher import DispatchBatchSummary, NotificationDispatcher


class NotificationWorker:
    """Bounded poll loop running NotificationDispatcher without overlapping HTTP work."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        settings: Settings | None = None,
        http_client: httpx.Client | None = None,
        poll_interval_seconds: float = 5.0,
    ) -> None:
        self._settings = settings or get_settings()
        self._dispatcher = NotificationDispatcher(
            session_factory,
            settings=self._settings,
            http_client=http_client,
        )
        self._poll_interval = max(0.5, float(poll_interval_seconds))
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run_once(self) -> DispatchBatchSummary:
        return self._dispatcher.run_once()

    def run_forever(self, *, max_cycles: int | None = None) -> int:
        cycles = 0
        while not self._stop_event.is_set():
            self._dispatcher.run_once()
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            self._stop_event.wait(self._poll_interval)
        return cycles
