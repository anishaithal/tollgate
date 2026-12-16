import time
from collections import deque
from gateway.limiters.base import RateLimiter


class SlidingWindow(RateLimiter):
    def __init__(self, limit: int, window_size: float):
        if limit <= 0 or window_size <= 0:
            raise ValueError("Limit and window size must be positive")

        self.limit = limit
        self.window_size = window_size
        self.requests = deque()

    def allow_request(self) -> bool:
        now = time.monotonic()

        # Remove timestamps outside the current window
        while self.requests and self.requests[0] <= now - self.window_size:
            self.requests.popleft()

        # Check whether the limit has been reached
        if len(self.requests) >= self.limit:
            return False

        # Record the allowed request
        self.requests.append(now)
        return True