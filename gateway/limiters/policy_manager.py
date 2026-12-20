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

    def policy_id_for(self, path: str) -> str:
        """
        Which policy governs this path: "route:<path>" for a configured
        route, otherwise "default". Used in Redis keys and in request logs.
        """
        if path in self.route_limiters:
            return f"route:{path}"
        return "default"

    async def allow_request(
        self,
        path: str,
        client_id: str
    ) -> RateLimitResult:

        policy_id = self.policy_id_for(path)
        limiter = self.route_limiters.get(path, self.default_limiter)

        scoped_client_id = f"{policy_id}:{client_id}"

        return await limiter.allow_request(scoped_client_id)