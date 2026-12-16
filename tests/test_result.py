from gateway.limiters.result import RateLimitResult

result = RateLimitResult(
    allowed=True,
    limit=10,
    remaining=9
)

print(result)
print(result.allowed)
print(result.remaining)