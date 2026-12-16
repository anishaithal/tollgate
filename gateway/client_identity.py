import os
import secrets

from dotenv import load_dotenv
from fastapi import Request, HTTPException


def load_api_keys():
    load_dotenv()

    key_a = os.getenv("CLIENT_A_API_KEY")
    key_b = os.getenv("CLIENT_B_API_KEY")

    if not key_a or not key_b:
        raise ValueError("API keys are missing")

    if key_a == key_b:
        raise ValueError("API keys must be different")

    return {
        key_a: "client_a",
        key_b: "client_b"
    }


def identify_client(request: Request, api_keys: dict) -> str:

    api_key = request.headers.get("X-API-Key")

    if api_key is None:
        ip = request.client.host if request.client else "unknown"
        return f"ip:{ip}"

    for valid_key, client_id in api_keys.items():

        if secrets.compare_digest(
            api_key.encode(),
            valid_key.encode()
        ):
            return f"api:{client_id}"

    raise HTTPException(
        status_code=401,
        detail="Invalid API key",
        headers={"WWW-Authenticate": "APIKey"}
    )