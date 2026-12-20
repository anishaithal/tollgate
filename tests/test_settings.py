"""
Tests for gateway deployment settings.

parse_settings() takes a plain dict, so most tests never touch the real
environment.
"""

from pathlib import Path

import pytest

from gateway.settings import PROJECT_ROOT, load_settings, parse_settings


def test_defaults_match_local_development():
    settings = parse_settings({})

    assert settings.backend_url == "http://127.0.0.1:8001"
    assert settings.backend_timeout == 5.0
    assert settings.backend_max_connections == 100
    assert settings.redis_host == "localhost"
    assert settings.redis_port == 6379
    assert settings.config_path == PROJECT_ROOT / "config.json"


def test_every_setting_can_be_overridden():
    settings = parse_settings({
        "BACKEND_URL": "https://api.internal:9000",
        "BACKEND_TIMEOUT": "2.5",
        "BACKEND_MAX_CONNECTIONS": "250",
        "REDIS_HOST": "redis.internal",
        "REDIS_PORT": "6380",
        "RATE_LIMIT_CONFIG": "/etc/gateway/policies.json",
    })

    assert settings.backend_url == "https://api.internal:9000"
    assert settings.backend_timeout == 2.5
    assert settings.backend_max_connections == 250
    assert settings.redis_host == "redis.internal"
    assert settings.redis_port == 6380
    assert settings.config_path == Path("/etc/gateway/policies.json")


def test_trailing_slash_is_removed_from_backend_url():
    # Paths are appended as "/products", so a trailing slash would give "//".
    settings = parse_settings({"BACKEND_URL": "http://backend:8001/"})

    assert settings.backend_url == "http://backend:8001"


def test_empty_value_falls_back_to_default():
    settings = parse_settings({"REDIS_HOST": "", "REDIS_PORT": ""})

    assert settings.redis_host == "localhost"
    assert settings.redis_port == 6379


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"BACKEND_URL": "127.0.0.1:8001"}, "BACKEND_URL"),
        ({"BACKEND_URL": "ftp://backend"}, "BACKEND_URL"),
        ({"BACKEND_URL": "http://"}, "BACKEND_URL"),
        ({"BACKEND_TIMEOUT": "soon"}, "BACKEND_TIMEOUT"),
        ({"BACKEND_TIMEOUT": "0"}, "BACKEND_TIMEOUT"),
        ({"BACKEND_TIMEOUT": "-1"}, "BACKEND_TIMEOUT"),
        ({"BACKEND_MAX_CONNECTIONS": "many"}, "BACKEND_MAX_CONNECTIONS"),
        ({"BACKEND_MAX_CONNECTIONS": "0"}, "BACKEND_MAX_CONNECTIONS"),
        ({"REDIS_PORT": "six"}, "REDIS_PORT"),
        ({"REDIS_PORT": "0"}, "REDIS_PORT"),
        ({"REDIS_PORT": "70000"}, "REDIS_PORT"),
    ],
)
def test_invalid_values_are_rejected_naming_the_variable(env, message):
    with pytest.raises(ValueError, match=message):
        parse_settings(env)


def test_load_settings_reads_the_environment(monkeypatch):
    monkeypatch.setenv("BACKEND_URL", "http://from-env:1234")
    monkeypatch.setenv("REDIS_PORT", "6390")

    settings = load_settings()

    assert settings.backend_url == "http://from-env:1234"
    assert settings.redis_port == 6390
