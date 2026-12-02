"""Thread-backed scheduler wrapper for the web UI.

The FastAPI process owns a single :class:`SchedulerService` which can be
started, stopped, or asked to run one pass on demand. The service is
config-aware: rebuild it any time the underlying config changes so the new
interval / portfolio takes effect.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from ..config import AppConfig
from ..runner import Runner

logger = logging.getLogger(__name__)


@dataclass
class SchedulerStatus:
    running: bool
    last_run_at: str | None
    last_run_deals: int | None
    last_error: str | None


class SchedulerService:
    """Owns at most one background thread running Runner.run_forever."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # Prevent manual and scheduled passes from racing through deduplication.
        self._run_lock = threading.Lock()
        self._restart_on_exit = False
        self._last_run_at: datetime | None = None
        self._last_run_deals: int | None = None
        self._last_error: str | None = None

    # -------------------------------------------------------------- config
    def replace_config(self, config: AppConfig) -> None:
        """Swap in a new config. Restart the loop if it was running."""
        with self._lock:
            was_running = self._thread is not None and self._thread.is_alive()
            if was_running:
                self._stop_locked()
            self._config = config
            if was_running:
                if self._thread is not None and self._thread.is_alive():
                    # The current pass could not stop within the join timeout.
                    # Restart with the new config as soon as it exits.
                    self._restart_on_exit = True
                else:
                    self._start_locked()

    # -------------------------------------------------------- start / stop
    def start(self) -> None:
        with self._lock:
            self._start_locked()

    def _start_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        runner = Runner(self._config)
        self._thread = threading.Thread(
            target=self._run, args=(runner,), name="vinted-scheduler", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            self._stop_locked(timeout=timeout)

    def _stop_locked(self, timeout: float = 5.0) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout=timeout)
        if not self._thread.is_alive():
            self._thread = None
        else:
            logger.warning("Scheduler pass is still in progress after %.1fs; retaining thread state.", timeout)

    # ----------------------------------------------------------- one-shot
    def run_once(self) -> int:
        """Run a single pass synchronously and return the deal count."""
        runner = Runner(self._config)
        with self._run_lock:
            try:
                deals = runner.run_once()
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise
            self._last_run_at = datetime.now(timezone.utc)
            self._last_run_deals = len(deals)
            self._last_error = None
            return len(deals)

    # ------------------------------------------------------------ status
    def status(self) -> SchedulerStatus:
        running = self._thread is not None and self._thread.is_alive()
        return SchedulerStatus(
            running=running,
            last_run_at=self._last_run_at.isoformat(timespec="seconds") if self._last_run_at else None,
            last_run_deals=self._last_run_deals,
            last_error=self._last_error,
        )

    # ---------------------------------------------------------- internal
    def _run(self, runner: Runner) -> None:
        """Wrap Runner.run_forever, catching errors and updating status."""
        try:
            # Runner.run_forever loops until the stop event is set. We monkey-patch
            # a status-tracking wrapper around run_once so each pass updates state.
            original = runner.run_once

            def tracked() -> list:
                with self._run_lock:
                    try:
                        deals = original()
                        self._last_run_at = datetime.now(timezone.utc)
                        self._last_run_deals = len(deals)
                        self._last_error = None
                        return deals
                    except Exception as exc:  # noqa: BLE001
                        self._last_error = f"{type(exc).__name__}: {exc}"
                        raise

            runner.run_once = tracked  # type: ignore[method-assign]
            runner.run_forever(stop_event=self._stop)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Scheduler thread crashed: %s", exc)
            self._last_error = f"{type(exc).__name__}: {exc}"
        finally:
            with self._lock:
                if self._restart_on_exit:
                    self._restart_on_exit = False
                    self._thread = None
                    self._start_locked()
