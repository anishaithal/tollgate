from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from contextlib import asynccontextmanager
from redis.asyncio import Redis
import json
from gateway.limiters.policy_manager import PolicyManager
import httpx
import time
import logging
from gateway.client_identity import load_api_keys, identify_client
from gateway.auth_guard import AuthFailureGuard
from gateway.log_writer import LogEntry, RequestLogWriter
from gateway.settings import load_settings

logger = logging.getLogger(__name__)


HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def filter_headers(headers):
    excluded = HOP_BY_HOP_HEADERS.copy()

    for name in headers.get("connection", "").split(","):
        if name.strip():
            excluded.add(name.strip().lower())

    return [
        (key, value)
        for key, value in headers.items()
        if key.lower() not in excluded
        and key.lower() not in {
            "host",
            "content-length",
            "x-api-key"
        }
    ]


@asynccontextmanager
async def lifespan(app: FastAPI):

    settings = load_settings()
    app.state.settings = settings

    with open(settings.config_path) as file:
        config = json.load(file)

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(settings.backend_timeout)
    ) as client:

        redis = Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            decode_responses=True
        )

        try:
            await redis.ping()

            app.state.http_client = client

            app.state.policy_manager = PolicyManager(redis, config)
            print("Default policy:", config["default"]["algorithm"])
            

            for path, policy in config["routes"].items():
                print(f"Route: {path} | Algorithm: {policy['algorithm']}")
            app.state.api_keys = load_api_keys()
            app.state.auth_guard = AuthFailureGuard(
                redis,
                max_failures=config["auth"]["max_failures"],
                window_size=config["auth"]["window_size"]
            )
            # Creates/migrates the log table, then starts the background
            # writer that request handlers hand log entries to.
            log_writer = RequestLogWriter()
            await log_writer.start()
            app.state.log_writer = log_writer

            try:
                yield
            finally:
                # Flush queued log entries before the process exits.
                await log_writer.stop()

        finally:
            await redis.aclose()

app = FastAPI(lifespan=lifespan)


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"]
)
async def gateway(path: str, request: Request):

    start_time = time.perf_counter()

    client_id = "unknown"
    status_code = 500
    allowed = None
    policy = None

    try:

        ip = request.client.host if request.client else "unknown"

        # Until authenticated, log the request under its IP address.
        client_id = f"ip:{ip}"

        auth_guard = request.app.state.auth_guard

        # Brute-force protection: an IP with too many failed keys is
        # refused before its key is even checked.
        retry_after = await auth_guard.blocked_for(ip)

        if retry_after:
            raise HTTPException(
                status_code=429,
                detail="Too many failed authentication attempts.",
                headers={"Retry-After": str(retry_after)}
            )

        try:
            client_id = identify_client(
                request,
                request.app.state.api_keys
            )
        except HTTPException:
            await auth_guard.record_failure(ip)
            raise

        policy_manager = request.app.state.policy_manager

        # Only set once the request reaches rate limiting; auth failures
        # are logged with no policy.
        policy = policy_manager.policy_id_for(request.url.path)

        result = await policy_manager.allow_request(
            request.url.path,
            client_id
        )

        allowed = result.allowed

        headers = {
            "X-RateLimit-Limit": str(result.limit),
            "X-RateLimit-Remaining": str(result.remaining)
        }

        if not result.allowed:

            headers["Retry-After"] = str(result.retry_after)

            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded. Try again later.",
                headers=headers
            )

        response = await forward_request(
            f"/{path}", request
        )

        response.headers.update(headers)

        status_code = response.status_code

        return response

    except HTTPException as exc:

        status_code = exc.status_code

        raise

    finally:

        latency_ms = (
            time.perf_counter() - start_time
        ) * 1000

        try:

            # Non-blocking: queues the entry for the background writer.
            request.app.state.log_writer.submit(LogEntry(
                client_id=client_id,
                method=request.method,
                path=request.url.path,
                status_code=status_code,
                allowed=allowed,
                latency_ms=latency_ms,
                policy=policy
            ))

        except Exception:

            logger.exception("Failed to save request log")

async def forward_request(path: str, request: Request):
    try:
        client = request.app.state.http_client

        response = await client.request(
            method=request.method,
            # Plain concatenation on purpose: path always starts with "/",
            # so the request stays on the backend host even for paths like
            # "//other-host/x" (httpx base_url would treat that as a host).
            url=f"{request.app.state.settings.backend_url}{path}",
            params=request.query_params,
            content=await request.body(),
            headers=filter_headers(request.headers)
        )

        response_headers = filter_headers(response.headers)

        return Response(
            content=response.content,
            status_code=response.status_code,
            headers=dict(response_headers)
        )

    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="Backend request timed out"
        )

    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail="Backend service unavailable"
        )