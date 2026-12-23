"""
End-to-end tests: a request goes through the whole gateway.

    test client --> gateway app (auth, brute-force guard, PolicyManager,
                    forwarding, logging) --> backend app

Real pieces: the gateway's lifespan and handler, Redis, the Lua scripts,
SQLite logging and the dummy backend. Both apps run in this process via
httpx.ASGITransport, so no servers or ports are needed.

Isolation: each test gets its own API keys, client names, client IP,
policy file and log database, and its Redis keys are deleted afterwards.
"""

import json
import secrets
import uuid
from dataclasses import dataclass

import aiosqlite
import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException

from backend.main import app as backend_app
from gateway.client_identity import hash_api_key
from gateway.main import app as gateway_app


# Small, deterministic limits: tiny refill rates and 1-hour windows, so no
# token or window resets in the middle of a test.
E2E_CONFIG = {
    "auth": {"max_failures": 3, "window_size": 300},
    "default": {"algorithm": "token_bucket", "capacity": 3, "refill_rate": 0.001},
    "routes": {
        "/products": {"algorithm": "token_bucket", "capacity": 4, "refill_rate": 0.001},
        "/echo": {"algorithm": "sliding_window", "limit": 2, "window_size": 3600},
        "/debug": {"algorithm": "fixed_window", "limit": 2, "window_size": 3600},
    },
}

BACKEND_URL = "http://backend.test"


class RecordingBackend(httpx.AsyncBaseTransport):
    """
    The gateway's HTTP client sends requests here. Records every request
    the backend receives and can simulate backend failures.
    """

    def __init__(self):
        self._app = httpx.ASGITransport(app=backend_app)
        self.requests: list[httpx.Request] = []
        self.fail_with: type[httpx.RequestError] | None = None

    async def handle_async_request(self, request):
        if self.fail_with is not None:
            raise self.fail_with("simulated backend failure", request=request)
        self.requests.append(request)
        return await self._app.handle_async_request(request)


@dataclass
class Gateway:
    client: httpx.AsyncClient
    backend: RecordingBackend
    keys: dict          # role -> plaintext API key
    names: dict         # role -> client name, as in "api:<name>"
    ip: str
    db_path: object

    def headers(self, role="alpha"):
        return {"X-API-Key": self.keys[role]}

    async def get(self, path, role="alpha", headers=None):
        return await self.client.get(
            path, headers={**self.headers(role), **(headers or {})}
        )

    async def logged_rows(self):
        """Flush the background log writer, then read every logged row."""
        await gateway_app.state.log_writer.stop()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM request_logs ORDER BY id"
            ) as cursor:
                return [dict(row) for row in await cursor.fetchall()]


@pytest_asyncio.fixture
async def gateway(tmp_path, monkeypatch, redis_client):
    suffix = uuid.uuid4().hex[:12]
    names = {"alpha": f"e2e_alpha_{suffix}", "beta": f"e2e_beta_{suffix}"}
    keys = {role: secrets.token_urlsafe(32) for role in names}
    ip = f"test-ip-{suffix}"

    config_path = tmp_path / "policies.json"
    config_path.write_text(json.dumps(E2E_CONFIG))
    db_path = tmp_path / "e2e_logs.db"

    # The gateway reads all of these in its lifespan. Environment variables
    # win over .env, so the real keys and real log database are not used.
    monkeypatch.setenv("API_KEY_HASHES", ",".join(
        f"{names[role]}:{hash_api_key(keys[role])}" for role in names
    ))
    monkeypatch.setenv("RATE_LIMIT_CONFIG", str(config_path))
    monkeypatch.setenv("LOG_DB_PATH", str(db_path))
    monkeypatch.setenv("BACKEND_URL", BACKEND_URL)

    backend = RecordingBackend()

    async with gateway_app.router.lifespan_context(gateway_app):
        # Send the gateway's backend traffic to the in-process backend.
        gateway_app.state.http_client = httpx.AsyncClient(transport=backend)

        transport = httpx.ASGITransport(app=gateway_app, client=(ip, 50000))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://gateway.test"
        ) as client:
            yield Gateway(client, backend, keys, names, ip, db_path)

        await gateway_app.state.http_client.aclose()

    for name in names.values():
        async for key in redis_client.scan_iter(f"rate_limit:*:api:{name}"):
            await redis_client.delete(key)
    await redis_client.delete(f"auth_fail:{ip}")


# --- Forwarding --------------------------------------------------------------


@pytest.mark.asyncio
async def test_valid_key_reaches_backend_and_gets_its_response(gateway):
    response = await gateway.get("/products")

    assert response.status_code == 200
    assert response.json()["products"][0] == {"id": 1, "name": "Laptop"}
    assert len(gateway.backend.requests) == 1


@pytest.mark.asyncio
async def test_method_query_and_body_are_forwarded(gateway):
    response = await gateway.client.post(
        "/echo?page=2",
        headers={**gateway.headers(), "Content-Type": "text/plain"},
        content=b"hello backend",
    )

    assert response.status_code == 200
    assert response.json() == {
        "method": "POST",
        "body": "hello backend",
        "content_type": "text/plain",
    }
    forwarded = gateway.backend.requests[0]
    assert forwarded.url.params["page"] == "2"


@pytest.mark.asyncio
async def test_api_key_is_not_forwarded_to_backend(gateway):
    await gateway.get("/products", headers={"X-Request-ID": "req-123"})

    forwarded = gateway.backend.requests[0]
    assert "x-api-key" not in forwarded.headers
    assert forwarded.headers["x-request-id"] == "req-123"


@pytest.mark.asyncio
async def test_backend_response_headers_are_passed_back(gateway):
    response = await gateway.get("/headers-test")

    assert response.headers["x-backend-service"] == "dummy-backend"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_double_slash_path_stays_on_the_backend_host(gateway):
    # "//evil.example/x" must not be treated as a URL with another host.
    # An absolute URL is used so the test client itself does not make that
    # mistake: the gateway really receives the path "//evil.example/x".
    response = await gateway.get("http://gateway.test//evil.example/x")

    assert response.status_code == 404  # the backend's own "not found"
    forwarded = gateway.backend.requests[0]
    assert forwarded.url.host == "backend.test"
    assert forwarded.url.path == "//evil.example/x"


# --- Authentication ----------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_key_is_rejected_before_the_backend(gateway):
    response = await gateway.client.get("/products")

    assert response.status_code == 401
    assert response.json() == {"detail": "Missing API key"}
    assert response.headers["www-authenticate"] == "APIKey"
    assert gateway.backend.requests == []


@pytest.mark.asyncio
async def test_wrong_key_is_rejected_before_the_backend(gateway):
    response = await gateway.client.get(
        "/products", headers={"X-API-Key": secrets.token_urlsafe(32)}
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid API key"}
    assert gateway.backend.requests == []


@pytest.mark.asyncio
async def test_repeated_bad_keys_block_the_ip_even_for_a_valid_key(gateway):
    for _ in range(3):  # max_failures in E2E_CONFIG
        bad = await gateway.client.get("/products", headers={"X-API-Key": "nope"})
        assert bad.status_code == 401

    blocked = await gateway.get("/products")  # correct key, same IP

    assert blocked.status_code == 429
    assert 0 < int(blocked.headers["retry-after"]) <= 300
    assert gateway.backend.requests == []


# --- Rate limiting -----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("/products", 4),       # token bucket route
        ("/echo", 2),           # sliding window route
        ("/debug", 2),          # fixed window route
        ("/not-a-route", 3),    # default policy
    ],
)
async def test_each_policy_allows_its_limit_then_returns_429(
    gateway, path, limit
):
    statuses = [(await gateway.get(path)).status_code for _ in range(limit)]
    rejected = await gateway.get(path)

    assert 429 not in statuses
    assert rejected.status_code == 429
    assert rejected.headers["x-ratelimit-limit"] == str(limit)
    assert rejected.headers["x-ratelimit-remaining"] == "0"
    assert int(rejected.headers["retry-after"]) >= 1
    # The rejected request never reached the backend.
    assert len(gateway.backend.requests) == limit


@pytest.mark.asyncio
async def test_allowed_responses_carry_rate_limit_headers(gateway):
    first = await gateway.get("/products")
    second = await gateway.get("/products")

    assert first.headers["x-ratelimit-limit"] == "4"
    assert first.headers["x-ratelimit-remaining"] == "3"
    assert second.headers["x-ratelimit-remaining"] == "2"


@pytest.mark.asyncio
async def test_one_client_hitting_its_limit_does_not_affect_another(gateway):
    for _ in range(2):
        await gateway.get("/echo", role="alpha")
    assert (await gateway.get("/echo", role="alpha")).status_code == 429

    assert (await gateway.get("/echo", role="beta")).status_code == 200


@pytest.mark.asyncio
async def test_one_route_hitting_its_limit_does_not_affect_another(gateway):
    for _ in range(2):
        await gateway.get("/echo")
    assert (await gateway.get("/echo")).status_code == 429

    assert (await gateway.get("/products")).status_code == 200


@pytest.mark.asyncio
async def test_unconfigured_paths_share_the_default_budget(gateway):
    for path in ["/a", "/b", "/c"]:
        await gateway.get(path)

    assert (await gateway.get("/d")).status_code == 429


# --- Backend failures --------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "status", "detail"),
    [
        (httpx.ReadTimeout, 504, "Backend request timed out"),
        (httpx.ConnectError, 502, "Backend service unavailable"),
    ],
)
async def test_backend_failures_map_to_gateway_errors(
    gateway, failure, status, detail
):
    gateway.backend.fail_with = failure

    response = await gateway.get("/products")

    assert response.status_code == status
    assert response.json() == {"detail": detail}


# --- Logging -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_outcome_is_logged_with_client_and_policy(gateway):
    alpha = f"api:{gateway.names['alpha']}"

    await gateway.get("/products")                          # 200
    await gateway.client.get("/products")                   # 401
    for _ in range(3):
        await gateway.get("/echo")                          # 200, 200, 429
    gateway.backend.fail_with = httpx.ConnectError
    await gateway.get("/products")                          # 502

    rows = await gateway.logged_rows()

    assert [
        (r["client_id"], r["path"], r["status_code"], r["allowed"], r["policy"])
        for r in rows
    ] == [
        (alpha, "/products", 200, 1, "route:/products"),
        (f"ip:{gateway.ip}", "/products", 401, None, None),
        (alpha, "/echo", 200, 1, "route:/echo"),
        (alpha, "/echo", 200, 1, "route:/echo"),
        (alpha, "/echo", 429, 0, "route:/echo"),
        (alpha, "/products", 502, 1, "route:/products"),
    ]
    assert all(r["method"] == "GET" and r["latency_ms"] >= 0 for r in rows)


# --- Response header fidelity --------------------------------------------------


@pytest.mark.asyncio
async def test_repeated_response_headers_are_all_passed_back(gateway):
    response = await gateway.get("/cookies")

    set_cookies = response.headers.get_list("set-cookie")
    assert len(set_cookies) == 2
    assert any(c.startswith("session=abc123") for c in set_cookies)
    assert any(c.startswith("theme=dark") for c in set_cookies)


@pytest.mark.asyncio
async def test_compressed_backend_response_is_readable_by_the_client(gateway):
    # The gateway reads the body through httpx, which decompresses it. The
    # client must not be told the body is gzip when it no longer is.
    response = await gateway.get("/gzip")

    assert response.status_code == 200
    assert response.json() == {"compressed": True}
    assert int(response.headers["content-length"]) == len(response.content)


# --- Backend connection pool ---------------------------------------------------


@pytest.mark.asyncio
async def test_backend_pool_keeps_every_connection_alive(tmp_path, monkeypatch):
    # Regression: httpx keeps only 20 idle connections by default, so above
    # 20 concurrent requests the gateway churned TCP connections until the
    # machine ran out of ephemeral ports (see docs/load_test_results.md).
    monkeypatch.setenv("API_KEY_HASHES", f"pool_check:{hash_api_key('k' * 43)}")
    monkeypatch.setenv("LOG_DB_PATH", str(tmp_path / "pool.db"))
    monkeypatch.setenv("BACKEND_MAX_CONNECTIONS", "64")

    async with gateway_app.router.lifespan_context(gateway_app):
        pool = gateway_app.state.http_client._transport._pool

        assert pool._max_connections == 64
        assert pool._max_keepalive_connections == 64


# --- Client disconnects ----------------------------------------------------------


@pytest.mark.asyncio
async def test_client_disconnect_is_logged_as_499_not_a_crash(gateway):
    # A client that goes away before its request body arrives (e.g. a load
    # generator stopping) is not a server error. Drive the handler with an
    # ASGI receive channel that reports a disconnect straight away.
    from starlette.requests import Request
    from gateway.main import gateway as gateway_handler

    scope = {
        "type": "http", "method": "POST", "scheme": "http",
        "path": "/echo", "raw_path": b"/echo", "query_string": b"",
        "headers": [(b"x-api-key", gateway.keys["alpha"].encode())],
        "client": (gateway.ip, 50000), "server": ("gateway.test", 80),
        "app": gateway_app,
    }

    async def receive():
        return {"type": "http.disconnect"}

    with pytest.raises(HTTPException) as exc_info:
        await gateway_handler("echo", Request(scope, receive))

    assert exc_info.value.status_code == 499
    assert gateway.backend.requests == []

    rows = await gateway.logged_rows()
    assert [(r["path"], r["status_code"]) for r in rows] == [("/echo", 499)]


# --- No unauthenticated routes ---------------------------------------------


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
@pytest.mark.asyncio
async def test_fastapi_builtin_pages_do_not_bypass_the_gateway(gateway, path):
    # FastAPI serves these itself by default, ahead of the catch-all route,
    # which would skip authentication, rate limiting and logging.
    response = await gateway.client.get(path)

    assert response.status_code == 401
