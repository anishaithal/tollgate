from abc import ABC, abstractmethod
from gateway.limiters.result import RateLimitResult


class AsyncRateLimiter(ABC):

    @abstractmethod
    async def allow_request(
        self,
        client_id: str
    ) -> RateLimitResult:
        pass