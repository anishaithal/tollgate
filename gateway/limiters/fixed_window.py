import time
from gateway.limiters.base import RateLimiter


class FixedWindow(RateLimiter):
    def __init__(self, limit: int, window_size: float):
        if limit <= 0 or window_size <= 0:
            raise ValueError("Limit and window size must be positive")

        self.limit = limit
        self.window_size = window_size
        self.window_id = None
        self.count = 0

    def allow_request(self) -> bool:
        current_window = int(
            time.monotonic() // self.window_size
        )

        # Start a new counter when the window changes
        if current_window != self.window_id:
            self.window_id = current_window
            self.count = 0

        if self.count < self.limit:
            self.count += 1
            return True

        return False