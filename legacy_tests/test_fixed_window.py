import time
from gateway.limiters.fixed_window import FixedWindow

limiter = FixedWindow(limit=5, window_size=10)

for i in range(7):
    print(f"Request {i + 1}: {limiter.allow_request()}")

print("Waiting for the next window...")
time.sleep(11)

print("Request 8:", limiter.allow_request())