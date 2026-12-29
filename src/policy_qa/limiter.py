"""Limit how many questions run and wait at once, and turn the rest away."""

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from . import metrics

logger = logging.getLogger(__name__)


class Overloaded(Exception):
    """There is no capacity for this request; the client should try again later."""


class Limiter:
    """Admit a fixed number of requests, with a short queue behind them.

    The model answers a few questions at a time. Accepting more does not make it
    faster; it only makes everyone wait longer.
    """

    def __init__(self, max_active, max_waiting, wait_seconds):
        """Set how many requests run, how many wait, and for how long."""
        self._slots = asyncio.Semaphore(max_active)
        self._waiting = 0
        self.max_waiting, self.wait_seconds = max_waiting, wait_seconds

    @asynccontextmanager
    async def slot(self):
        """Hold one slot, or raise Overloaded if the queue is full or too slow."""
        started = time.perf_counter()
        if self._slots.locked():
            await self._wait()
        else:
            await self._slots.acquire()
        metrics.API_WAIT.observe(time.perf_counter() - started)
        try:
            yield
        finally:
            self._slots.release()

    async def _wait(self):
        """Queue for a slot. Refusing at once is kinder than a wait that will fail."""
        if self._waiting >= self.max_waiting:
            metrics.API_REJECTED.labels("queue_full").inc()
            logger.warning("Question refused: queue_full")
            raise Overloaded
        self._waiting += 1
        metrics.API_WAITING.set(self._waiting)
        try:
            await asyncio.wait_for(self._slots.acquire(), self.wait_seconds)
        except TimeoutError:
            metrics.API_REJECTED.labels("wait_timeout").inc()
            logger.warning("Question refused: wait_timeout")
            raise Overloaded from None
        finally:
            self._waiting -= 1
            metrics.API_WAITING.set(self._waiting)
