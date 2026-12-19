"""
Unit tests for API key loading and client identification.

No Redis or network needed: keys and hashes are generated inside the tests,
so these never depend on the real .env.
"""

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from gateway.client_identity import (
    hash_api_key,
    identify_client,
    parse_api_key_hashes,
)


KEY_A = "test-key-for-client-a"
KEY_B = "test-key-for-client-b"
HASH_A = hash_api_key(KEY_A)
HASH_B = hash_api_key(KEY_B)


def make_request(headers: dict | None = None) -> Request:
    """Build a minimal Starlette Request without running a server."""
    raw_headers = [
        (name.lower().encode(), value.encode())
        for name, value in (headers or {}).items()
    ]
    return Request({
        "type": "http",
        "headers": raw_headers,
        "client": ("203.0.113.7", 50000),
    })


# --- Hashing -----------------------------------------------------------------


def test_hash_matches_known_sha256_value():
    # Published SHA-256 test vector for "abc"
    assert hash_api_key("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


# --- Parsing API_KEY_HASHES --------------------------------------------------


def test_parses_valid_entries_into_hash_to_client_map():
    raw = f"client_a:{HASH_A}, client_b:{HASH_B}"

    assert parse_api_key_hashes(raw) == {
        HASH_A: "client_a",
        HASH_B: "client_b",
    }


def test_uppercase_hash_is_accepted():
    assert parse_api_key_hashes(f"client_a:{HASH_A.upper()}") == {
        HASH_A: "client_a"
    }


@pytest.mark.parametrize(
    "raw, message_fragment",
    [
        ("", "empty or not set"),
        ("   ", "empty or not set"),
        (f"{HASH_A}", "malformed"),                      # no client name
        (f":{HASH_A}", "malformed"),                     # empty client name
        (f"client a:{HASH_A}", "client name"),           # space in name
        ("client_a:abc123", "64-character"),             # too short
        (f"client_a:{'g' * 64}", "64-character"),        # not hex
        (f"client_a:{HASH_A},client_a:{HASH_B}", "Duplicate client"),
        (f"client_a:{HASH_A},client_b:{HASH_A}", "same key"),
        (f"client_a:{HASH_A},", "malformed"),            # trailing comma
    ],
)
def test_invalid_config_is_rejected(raw, message_fragment):
    with pytest.raises(ValueError, match=message_fragment):
        parse_api_key_hashes(raw)


def test_error_does_not_leak_plaintext_key_pasted_by_mistake():
    plaintext = "sk_live_this_should_have_been_hashed"

    with pytest.raises(ValueError) as error:
        parse_api_key_hashes(f"client_a:{plaintext}")

    assert plaintext not in str(error.value)


# --- identify_client ---------------------------------------------------------


API_KEYS = {HASH_A: "client_a", HASH_B: "client_b"}


@pytest.mark.parametrize(
    "key, expected_client",
    [(KEY_A, "api:client_a"), (KEY_B, "api:client_b")],
)
def test_valid_key_identifies_its_client(key, expected_client):
    request = make_request({"X-API-Key": key})

    assert identify_client(request, API_KEYS) == expected_client


@pytest.mark.parametrize(
    "bad_key",
    [
        "wrong-key",
        KEY_A + " ",          # near miss: trailing space
        HASH_A,               # sending the stored hash must not work
    ],
)
def test_invalid_key_is_rejected_with_401(bad_key):
    request = make_request({"X-API-Key": bad_key})

    with pytest.raises(HTTPException) as error:
        identify_client(request, API_KEYS)

    assert error.value.status_code == 401
    assert error.value.detail == "Invalid API key"
    assert error.value.headers == {"WWW-Authenticate": "APIKey"}


@pytest.mark.parametrize(
    "headers",
    [
        {},                         # no X-API-Key header at all
        {"X-API-Key": ""},          # header present but empty
        {"Authorization": KEY_A},   # valid key, but in the wrong header
    ],
)
def test_missing_key_is_rejected_with_401(headers):
    request = make_request(headers)

    with pytest.raises(HTTPException) as error:
        identify_client(request, API_KEYS)

    assert error.value.status_code == 401
    assert error.value.detail == "Missing API key"
    assert error.value.headers == {"WWW-Authenticate": "APIKey"}
