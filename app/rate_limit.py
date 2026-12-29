from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    remaining: int
    reset_epoch: int
    retry_after: int


class RateLimiter:
    def __init__(self, window_seconds: int = 60) -> None:
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._next_cleanup = 0.0

    def check(self, client_id: str, rpm: int) -> RateLimitDecision:
        limit = max(1, int(rpm))
        with self._lock:
            now = time.time()
            cutoff = now - self.window_seconds
            if now >= self._next_cleanup:
                expired = [
                    owner for owner, bucket in self._buckets.items()
                    if not bucket or bucket[-1] <= cutoff
                ]
                for owner in expired:
                    del self._buckets[owner]
                self._next_cleanup = now + self.window_seconds

            bucket = self._buckets[client_id]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                # After a downgrade, several earlier requests may need to expire.
                reset_at = bucket[-limit] + self.window_seconds
                retry_after = max(1, math.ceil(reset_at - now))
                return RateLimitDecision(
                    allowed=False,
                    remaining=0,
                    reset_epoch=int(math.ceil(reset_at)),
                    retry_after=retry_after,
                )

            bucket.append(now)
            reset_at = bucket[0] + self.window_seconds
            return RateLimitDecision(
                allowed=True,
                remaining=max(0, limit - len(bucket)),
                reset_epoch=int(math.ceil(reset_at)),
                retry_after=0,
            )

    @staticmethod
    def headers(decision: RateLimitDecision) -> dict[str, str]:
        out = {
            "X-RateLimit-Remaining": str(decision.remaining),
            "X-RateLimit-Reset": str(decision.reset_epoch),
        }
        if not decision.allowed:
            out["Retry-After"] = str(decision.retry_after)
        return out
