"""
Locust load tests for the gateway.

Two user types; pick one per run with the class name on the command line:

    BackendUser   - calls the dummy backend directly (baseline)
    GatewayUser   - calls the same endpoint through the gateway

Users send requests back to back (no think time), so a run measures how
much load the system takes, not a realistic browsing pattern.

The API key is read from LOAD_TEST_API_KEY, or else CLIENT_A_API_KEY in
.env.client. It is never printed.

See loadtests/run_all.sh for the exact commands used for the results.
"""

import os
from pathlib import Path

from dotenv import dotenv_values
from locust import FastHttpUser, constant, task


ENDPOINT = "/products"

ENV_CLIENT_FILE = Path(__file__).resolve().parent.parent / ".env.client"


def load_api_key() -> str:
    key = os.getenv("LOAD_TEST_API_KEY")
    if not key and ENV_CLIENT_FILE.exists():
        key = dotenv_values(ENV_CLIENT_FILE).get("CLIENT_A_API_KEY")
    if not key:
        raise RuntimeError(
            "Set LOAD_TEST_API_KEY or CLIENT_A_API_KEY in .env.client"
        )
    return key


class BackendUser(FastHttpUser):
    wait_time = constant(0)

    @task
    def products(self):
        self.client.get(ENDPOINT)


class GatewayUser(FastHttpUser):
    wait_time = constant(0)

    def on_start(self):
        self.headers = {"X-API-Key": load_api_key()}

    @task
    def products(self):
        # A 429 is the gateway working as designed, not a failure. Only
        # other errors (401, 5xx, connection errors) count as failures.
        with self.client.get(
            ENDPOINT, headers=self.headers, catch_response=True
        ) as response:
            if response.status_code in (200, 429):
                response.success()
            else:
                response.failure(f"unexpected status {response.status_code}")
