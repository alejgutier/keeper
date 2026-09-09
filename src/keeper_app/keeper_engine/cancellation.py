from __future__ import annotations

import threading
from typing import Callable

from .errors import OperationCancelledError


class CancellationToken:
    """Cooperative cancellation plus best-effort cancellation of active SQL."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._callbacks: list[Callable[[], object]] = []
        self._lock = threading.RLock()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def register(self, callback: Callable[[], object]) -> None:
        with self._lock:
            self._callbacks.append(callback)
            already_cancelled = self._event.is_set()
        if already_cancelled:
            callback()

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            callbacks = tuple(self._callbacks)
        for callback in callbacks:
            try:
                callback()
            except Exception:
                continue

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise OperationCancelledError(
                "La ejecución fue cancelada por el usuario en un punto seguro"
            )
