"""Per-chat sliding-window rate limit for the public bot."""
from __future__ import annotations

import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self, per_minute: int = 8, clock=time.monotonic):
        self.per_minute = per_minute
        self.clock = clock
        self.hits: dict[int, deque] = defaultdict(deque)

    def allow(self, chat_id: int) -> bool:
        now = self.clock()
        q = self.hits[chat_id]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_minute:
            return False
        q.append(now)
        return True
