import time
from gateway.limiters.token_bucket import TokenBucket

bucket = TokenBucket(capacity=5, refill_rate=1)

for i in range(7):
    print(f"Request {i + 1}: {bucket.allow_request()}")

print("Waiting 2 seconds...")
time.sleep(2)

print("Request 8:", bucket.allow_request())
print("Request 9:", bucket.allow_request())
print("Request 10:", bucket.allow_request())