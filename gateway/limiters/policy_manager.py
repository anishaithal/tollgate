from redis.asyncio import Redis
from gateway.limiters.factory import create_limiter
from gateway.limiters.result import RateLimitResult


class PolicyManager:
    def __init__(self, redis: Redis, config: dict):

        self.default_limiter = create_limiter(
            redis,
            config["default"]
        )

        self.route_limiters = {}

        for path, policy in config["routes"].items():
            self.route_limiters[path] = create_limiter(
                redis,
                policy
            )

    async def allow_request(
        self,
        path: str,
        client_id: str
    ) -> RateLimitResult:

        if path in self.route_limiters:
            limiter = self.route_limiters[path]
            policy_id = f"route:{path}"
        else:
            limiter = self.default_limiter
            policy_id = "default"

        scoped_client_id = f"{policy_id}:{client_id}"

        return await limiter.allow_request(scoped_client_id)