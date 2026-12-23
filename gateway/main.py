from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from starlette.requests import ClientDisconnect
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


# httpx hands the gateway the backend body already decompressed, so the
# original Content-Encoding no longer describes it.
RESPONSE_ONLY_EXCLUDED = {"content-encoding"}


def filter_headers(headers, extra_excluded=frozenset()):
    excluded = HOP_BY_HOP_HEADERS | set(extra_excluded)

    for name in headers.get("connection", "").split(","):
        if name.strip():
            excluded.add(name.strip().lower())

    # httpx.Headers.items() comma-joins repeated headers (two Set-Cookie
    # lines become one, which breaks cookies); multi_items() keeps them
    # separate. Starlette request headers already list each one.
    pairs = (
        headers.multi_items()
        if isinstance(headers, httpx.Headers)
        else headers.items()
    )

    return [
        (key, value)
        for key, value in pairs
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

    # Keep as many idle connections as may be in use at once. httpx's
    # default keeps only 20: above 20 concurrent requests, every extra one
    # opened and closed its own TCP connection, which exhausted the
    # machine's ephemeral ports under load (docs/load_test_results.md).
    limits = httpx.Limits(
        max_connections=settings.backend_max_connections,
        max_keepalive_connections=settings.backend_max_connections
    )

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(settings.backend_timeout),
        limits=limits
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

# openapi_url=None also turns off /docs and /redoc. FastAPI would answer all
# three itself, before the catch-all route below, with no API key, rate limit
# or log entry, and would hide the backend's own pages at those paths.
app = FastAPI(lifespan=lifespan, openapi_url=None)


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

# Not an official HTTP status: nginx's convention for "client closed the
# connection before the response". Only ever seen in logs; the client is
# gone, so nothing is actually sent back.
CLIENT_CLOSED_REQUEST = 499


async def forward_request(path: str, request: Request):
    try:
        body = await request.body()
    except ClientDisconnect:
        raise HTTPException(
            status_code=CLIENT_CLOSED_REQUEST,
            detail="Client closed request"
        )

    try:
        client = request.app.state.http_client

        response = await client.request(
            method=request.method,
            # Plain concatenation on purpose: path always starts with "/",
            # so the request stays on the backend host even for paths like
            # "//other-host/x" (httpx base_url would treat that as a host).
            url=f"{request.app.state.settings.backend_url}{path}",
            params=request.query_params,
            content=body,
            headers=filter_headers(request.headers)
        )

        proxied = Response(
            content=response.content,
            status_code=response.status_code
        )

        # append, not a dict: repeated headers must stay separate lines.
        # Content-Length is set by Response from the (decompressed) body.
        for key, value in filter_headers(
            response.headers, RESPONSE_ONLY_EXCLUDED
        ):
            proxied.headers.append(key, value)

        return proxied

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