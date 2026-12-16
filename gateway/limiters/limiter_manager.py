import asyncio

from gateway.limiters.token_bucket import TokenBucket
from gateway.limiters.fixed_window import FixedWindow
from gateway.limiters.sliding_window import SlidingWindow


class LimiterManager:
    def __init__(self, strategy="token_bucket"):
        self.strategy = strategy
        self.limiters = {}
        self.lock = asyncio.Lock()

        if strategy not in {
            "token_bucket",
            "fixed_window",
            "sliding_window"
        }:
            raise ValueError(f"Unknown strategy: {strategy}")

    def create_limiter(self):
        if self.strategy == "token_bucket":
            return TokenBucket(capacity=5, refill_rate=1)

        elif self.strategy == "fixed_window":
            return FixedWindow(limit=5, window_size=10)

        elif self.strategy == "sliding_window":
            return SlidingWindow(limit=5, window_size=10)

    async def allow_request(self, client_id: str) -> bool:
        async with self.lock:
            if client_id not in self.limiters:
                self.limiters[client_id] = self.create_limiter()

            return self.limiters[client_id].allow_request()