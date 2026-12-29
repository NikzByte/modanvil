"""Background task worker utilities built on PySide6 QThreadPool."""

from __future__ import annotations

import logging
import threading
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Signal

logger = logging.getLogger(__name__)


class CancellationToken:
    """Thread-safe cancellation flag shared with background workers."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()


class WorkerSignals(QObject):
    """Qt signals emitted by a FunctionWorker."""

    started = Signal()
    progress = Signal(int, int, str)  # current, total, message
    result = Signal(object)
    error = Signal(str, str)  # user_message, traceback_text
    finished = Signal()


class FunctionWorker(QRunnable):
    """Generic QRunnable that executes a callable on Qt's thread pool."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *args: Any,
        pass_progress: bool = False,
        pass_cancel: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.pass_progress = pass_progress
        self.pass_cancel = pass_cancel
        self.signals = WorkerSignals()
        self.cancel_token = CancellationToken()

    def cancel(self) -> None:
        self.cancel_token.cancel()

    def _safe_emit(self, signal: Any, *payload: Any) -> None:
        if self.cancel_token.is_cancelled:
            return
        try:
            signal.emit(*payload)
        except RuntimeError:
            # Qt window/application was closed while this background task was running
            pass

    def run(self) -> None:
        self._safe_emit(self.signals.started)
        try:
            call_kwargs = dict(self.kwargs)
            if self.pass_progress:
                call_kwargs["progress_callback"] = self._emit_progress
            if self.pass_cancel:
                call_kwargs["cancel_token"] = self.cancel_token
            output = self.fn(*self.args, **call_kwargs)
            self._safe_emit(self.signals.result, output)
        except Exception as exc:
            tb = traceback.format_exc()
            logger.exception("Background worker error: %s", exc)
            self._safe_emit(self.signals.error, str(exc), tb)
        finally:
            self._safe_emit(self.signals.finished)

    def _emit_progress(self, current: int, total: int, message: str = "") -> None:
        self._safe_emit(self.signals.progress, current, total, message)
