import threading
import time
from collections import deque
from typing import Callable, Optional


class CallRateLimiter:
    """Blocks until one more broker call fits under both the per-second and the per-minute limit.

    It keeps the times of the calls made in the last minute (a sliding window), so a burst can never put more than the
    limit into any one-second or one-minute span. A limit of None switches that window off.
    """

    def __init__(
        self,
        max_per_second: Optional[int],
        max_per_minute: Optional[int],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._windows = [(1.0, max_per_second), (60.0, max_per_minute)]
        for _, limit in self._windows:
            if limit is not None and limit < 1:
                raise ValueError(f"a call limit must be at least 1 or None, got {limit}")
        self._clock, self._sleep = clock, sleep
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Wait for a free slot, then take it."""
        while True:
            with self._lock:
                now = self._clock()
                wait = self._seconds_until_free(now)
                if wait <= 0:
                    self._calls.append(now)
                    return
            self._sleep(wait)

    def _seconds_until_free(self, now: float) -> float:
        longest = max(length for length, _ in self._windows)
        while self._calls and now - self._calls[0] >= longest:
            self._calls.popleft()
        wait = 0.0
        for length, limit in self._windows:
            if limit is None:
                continue
            inside = [t for t in self._calls if now - t < length]
            if len(inside) >= limit:
                wait = max(wait, inside[-limit] + length - now)
        return wait
