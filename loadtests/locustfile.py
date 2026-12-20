"""
Locust load tests for the gateway.

User types; pick them per run with class names on the command line:

    BackendUser   - calls the dummy backend directly (baseline)
    GatewayUser   - calls the same endpoint through the gateway
    ClientAUser,  - correctness run: two clients, each spreading requests
    ClientBUser     over three routes with three different algorithms
                    (see loadtests/run_correctness.sh)

Users send requests back to back (no think time), so a run measures how
much load the system takes, not a realistic browsing pattern.

The API key is read from LOAD_TEST_API_KEY, or else CLIENT_A_API_KEY in
.env.client (ClientBUser: CLIENT_B_API_KEY). Keys are never printed.

See loadtests/run_all.sh for the exact commands used for the results.
"""

import os
from pathlib import Path

from dotenv import dotenv_values
from locust import FastHttpUser, constant, task


ENDPOINT = "/products"

ENV_CLIENT_FILE = Path(__file__).resolve().parent.parent / ".env.client"


def load_api_key(name: str = "CLIENT_A_API_KEY") -> str:
    key = os.getenv("LOAD_TEST_API_KEY") if name == "CLIENT_A_API_KEY" else None
    if not key and ENV_CLIENT_FILE.exists():
        key = dotenv_values(ENV_CLIENT_FILE).get(name)
    if not key:
        raise RuntimeError(f"Set {name} in .env.client")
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


# --- correctness run ---------------------------------------------------

# One route per algorithm in config.json. The dummy backend has no /search
# or /login, so a request the gateway lets through comes back 404 from the
# backend there; that still counts as "allowed" for the rate limiter.
CORRECTNESS_ROUTES = {
    "/products": (200, 429),
    "/search": (404, 429),
    "/login": (404, 429),
}


class _ClientUser(FastHttpUser):
    abstract = True
    wait_time = constant(0)
    client_name = ""
    key_variable = ""

    def on_start(self):
        self.headers = {"X-API-Key": load_api_key(self.key_variable)}

    def _call(self, path):
        expected = CORRECTNESS_ROUTES[path]
        # name= keeps each client's routes apart in Locust's CSV, so the
        # checker can compare them with the gateway's log per client.
        with self.client.get(
            path, headers=self.headers, catch_response=True,
            name=f"{self.client_name} {path}",
        ) as response:
            if response.status_code in expected:
                response.success()
            else:
                response.failure(f"unexpected status {response.status_code}")

    @task
    def products(self):
        self._call("/products")

    @task
    def search(self):
        self._call("/search")

    @task
    def login(self):
        self._call("/login")


class ClientAUser(_ClientUser):
    client_name = "client_a"
    key_variable = "CLIENT_A_API_KEY"


class ClientBUser(_ClientUser):
    client_name = "client_b"
    key_variable = "CLIENT_B_API_KEY"
