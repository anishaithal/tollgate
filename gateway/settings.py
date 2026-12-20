"""
Gateway deployment settings, read from environment variables (or .env).

These say *where things are* (backend, Redis, the policy file), which
changes between a laptop, a test run and a server. The rate-limit
policies themselves stay in config.json.

Every variable is optional; the defaults match local development.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "BACKEND_URL": "http://127.0.0.1:8001",
    "BACKEND_TIMEOUT": "5.0",
    "BACKEND_MAX_CONNECTIONS": "100",
    "REDIS_HOST": "localhost",
    "REDIS_PORT": "6379",
    "RATE_LIMIT_CONFIG": str(PROJECT_ROOT / "config.json"),
}


@dataclass(frozen=True)
class Settings:
    backend_url: str
    backend_timeout: float
    backend_max_connections: int
    redis_host: str
    redis_port: int
    config_path: Path


def _get(env: dict, name: str) -> str:
    # An empty value (BACKEND_URL=) means "not set", not "empty string".
    return env.get(name) or DEFAULTS[name]


def parse_settings(env: dict) -> Settings:
    """Build and validate Settings from a mapping of variables."""

    backend_url = _get(env, "BACKEND_URL").rstrip("/")
    parsed = urlparse(backend_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(
            "BACKEND_URL must be an http:// or https:// URL, "
            f"got {backend_url!r}"
        )

    try:
        backend_timeout = float(_get(env, "BACKEND_TIMEOUT"))
    except ValueError:
        raise ValueError("BACKEND_TIMEOUT must be a number of seconds") from None
    if backend_timeout <= 0:
        raise ValueError("BACKEND_TIMEOUT must be positive")

    try:
        backend_max_connections = int(_get(env, "BACKEND_MAX_CONNECTIONS"))
    except ValueError:
        raise ValueError("BACKEND_MAX_CONNECTIONS must be an integer") from None
    if backend_max_connections < 1:
        raise ValueError("BACKEND_MAX_CONNECTIONS must be at least 1")

    try:
        redis_port = int(_get(env, "REDIS_PORT"))
    except ValueError:
        raise ValueError("REDIS_PORT must be an integer") from None
    if not 1 <= redis_port <= 65535:
        raise ValueError("REDIS_PORT must be between 1 and 65535")

    return Settings(
        backend_url=backend_url,
        backend_timeout=backend_timeout,
        backend_max_connections=backend_max_connections,
        redis_host=_get(env, "REDIS_HOST"),
        redis_port=redis_port,
        config_path=Path(_get(env, "RATE_LIMIT_CONFIG")),
    )


def load_settings() -> Settings:
    load_dotenv()
    return parse_settings(os.environ)
