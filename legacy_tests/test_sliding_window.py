import time
from gateway.limiters.sliding_window import SlidingWindow

limiter = SlidingWindow(limit=5, window_size=3)

for i in range(7):
    print(f"Request {i + 1}: {limiter.allow_request()}")

print("Waiting 3.2 seconds...")
time.sleep(3.2)

print("Request 8:", limiter.allow_request())