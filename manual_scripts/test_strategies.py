from gateway.limiters.base import RateLimiter
from gateway.limiters.token_bucket import TokenBucket
from gateway.limiters.fixed_window import FixedWindow
from gateway.limiters.sliding_window import SlidingWindow


strategies = {
    "Token Bucket": TokenBucket(capacity=3, refill_rate=1),
    "Fixed Window": FixedWindow(limit=3, window_size=10),
    "Sliding Window": SlidingWindow(limit=3, window_size=10),
}

for name, limiter in strategies.items():
    print(f"\nTesting {name}")

    assert isinstance(limiter, RateLimiter)

    for i in range(4):
        print(f"Request {i + 1}: {limiter.allow_request()}")