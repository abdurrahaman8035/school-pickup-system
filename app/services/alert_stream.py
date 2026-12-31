"""Thread-safe in-process pub/sub broker for instant Server-Sent Events (SSE) classroom alerts."""

import asyncio
import threading
from typing import Dict, Set, Tuple


Subscriber = Tuple[asyncio.AbstractEventLoop, asyncio.Queue]


def _enqueue_coalesced(queue: asyncio.Queue) -> None:
    """Push a wake-up signal onto an asyncio.Queue, coalescing duplicate pending wakeups."""
    if not queue.empty():
        return
    try:
        queue.put_nowait(True)
    except asyncio.QueueFull:
        pass


class AlertStreamBroker:
    """Broadcasts school-scoped wake-up notifications whenever GateAlert state changes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: Dict[int, Set[Subscriber]] = {}

    def subscribe(self, school_id: int) -> Subscriber:
        """Register the current event loop and queue for alerts belonging to school_id."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=4)
        sub: Subscriber = (loop, queue)
        with self._lock:
            self._subscribers.setdefault(school_id, set()).add(sub)
        return sub

    def unsubscribe(self, school_id: int, sub: Subscriber) -> None:
        """Remove a subscriber when an SSE connection closes."""
        with self._lock:
            subs = self._subscribers.get(school_id)
            if not subs:
                return
            subs.discard(sub)
            if not subs:
                self._subscribers.pop(school_id, None)

    def publish(self, school_id: int) -> None:
        """Wake up all active classroom alert streams for school_id from any sync/async context."""
        if not school_id:
            return
        with self._lock:
            targets = list(self._subscribers.get(school_id, ()))
        for loop, queue in targets:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(_enqueue_coalesced, queue)
            except RuntimeError:
                pass


alert_stream_broker = AlertStreamBroker()
