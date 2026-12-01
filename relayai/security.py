import hmac
import math
import time
from collections import deque
from collections.abc import Callable


def keys_match(candidate: str, expected: str) -> bool:
    """Compare in constant time, so response timing does not reveal the key."""
    return hmac.compare_digest(candidate.encode(), expected.encode())


class RateLimiter:
    """Sliding-window limiter held in memory, so limits apply to one process only."""

    def __init__(
        self,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str) -> int | None:
        """Count a request. Returns None if allowed, or the seconds to wait if not."""
        now = self._clock()
        self._discard_expired(now)
        hits = self._hits.get(key, deque())
        if len(hits) >= self._limit:
            oldest = hits[0] if hits else now
            return max(1, math.ceil(self._window - (now - oldest)))
        hits.append(now)
        self._hits[key] = hits
        return None

    def _discard_expired(self, now: float) -> None:
        for key, hits in list(self._hits.items()):
            while hits and hits[0] <= now - self._window:
                hits.popleft()
            if not hits:
                del self._hits[key]
