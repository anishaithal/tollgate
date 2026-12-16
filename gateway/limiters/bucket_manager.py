import asyncio
from gateway.limiters.token_bucket import TokenBucket


class BucketManager:
    def __init__(self, capacity=5, refill_rate=1):
        self.capacity = capacity
        self.refill_rate = refill_rate
        self.buckets = {}
        self.lock = asyncio.Lock()

    async def allow_request(self, client_id: str) -> bool:
        async with self.lock:
            if client_id not in self.buckets:
                self.buckets[client_id] = TokenBucket(
                    capacity=self.capacity,
                    refill_rate=self.refill_rate
                )

            return self.buckets[client_id].allow_request()