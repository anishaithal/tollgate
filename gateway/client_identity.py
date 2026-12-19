import hashlib
import os
import re

from dotenv import load_dotenv
from fastapi import Request, HTTPException


API_KEY_HASHES_ENV = "API_KEY_HASHES"

# Client names end up in Redis keys and logs, so keep them simple.
_CLIENT_NAME = re.compile(r"[A-Za-z0-9_-]+")

# A SHA-256 digest written as hex is exactly 64 characters, 0-9 / a-f.
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def hash_api_key(api_key: str) -> str:
    """SHA-256 of the key, as lowercase hex. Used both at startup and per request."""
    return hashlib.sha256(api_key.encode()).hexdigest()


def parse_api_key_hashes(raw: str) -> dict[str, str]:
    """
    Turn "client_a:<hash>,client_b:<hash>" into {hash: client_name}.

    Raises ValueError on anything suspicious, so a bad config stops the
    gateway at startup. Error messages never echo the hash field, in case
    someone pasted a plaintext key there by mistake.
    """
    if not raw or not raw.strip():
        raise ValueError(f"{API_KEY_HASHES_ENV} is empty or not set")

    hash_to_client: dict[str, str] = {}
    seen_clients: set[str] = set()

    for position, entry in enumerate(raw.split(","), start=1):
        client, separator, key_hash = entry.strip().partition(":")
        client = client.strip()
        key_hash = key_hash.strip().lower()

        if not separator or not client:
            raise ValueError(
                f"{API_KEY_HASHES_ENV} entry #{position} is malformed: "
                "expected client_name:sha256_hash"
            )

        if not _CLIENT_NAME.fullmatch(client):
            raise ValueError(
                f"{API_KEY_HASHES_ENV} entry #{position}: client name may "
                "only contain letters, digits, '_' and '-'"
            )

        if not _SHA256_HEX.fullmatch(key_hash):
            raise ValueError(
                f"Client {client!r}: key hash must be a 64-character "
                "SHA-256 hex digest (store the hash, not the key)"
            )

        if client in seen_clients:
            raise ValueError(f"Duplicate client name {client!r}")

        if key_hash in hash_to_client:
            raise ValueError(
                f"Client {client!r} has the same key as "
                f"{hash_to_client[key_hash]!r}"
            )

        seen_clients.add(client)
        hash_to_client[key_hash] = client

    return hash_to_client


def load_api_keys() -> dict[str, str]:
    """Read API_KEY_HASHES from the environment (or .env) at startup."""
    load_dotenv()

    return parse_api_key_hashes(os.getenv(API_KEY_HASHES_ENV, ""))


def _unauthorized(detail: str) -> HTTPException:
    # WWW-Authenticate tells the client *how* to authenticate (RFC 9110).
    return HTTPException(
        status_code=401,
        detail=detail,
        headers={"WWW-Authenticate": "APIKey"}
    )


def identify_client(request: Request, api_keys: dict) -> str:
    """
    Return "api:<client_name>" for a valid key, otherwise raise 401.
    Every route requires a key: there is no anonymous access.
    """
    api_key = request.headers.get("X-API-Key")

    # Header absent, or present but empty ("X-API-Key:").
    if not api_key:
        raise _unauthorized("Missing API key")

    # Hash the presented key and look the hash up. We never store or
    # compare plaintext keys.
    client_name = api_keys.get(hash_api_key(api_key))

    if client_name is None:
        raise _unauthorized("Invalid API key")

    return f"api:{client_name}"
