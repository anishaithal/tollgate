"""
Generate a new API key for a client.

Usage (from the project root):
    python -m scripts.generate_api_key <client_name>

Prints:
  - the plaintext key: give this to the client, it is shown only once
  - the API_KEY_HASHES entry: add this to the gateway's .env
"""

import secrets
import sys

from gateway.client_identity import hash_api_key


def main():
    if len(sys.argv) != 2:
        print("Usage: python -m scripts.generate_api_key <client_name>")
        sys.exit(1)

    client_name = sys.argv[1]

    # 32 random bytes -> 43 URL-safe characters (256 bits of entropy).
    api_key = secrets.token_urlsafe(32)

    print(f"API key for {client_name} (give to client, store securely):")
    print(f"  {api_key}")
    print()
    print("Add this entry to API_KEY_HASHES in the gateway's .env:")
    print(f"  {client_name}:{hash_api_key(api_key)}")


if __name__ == "__main__":
    main()
