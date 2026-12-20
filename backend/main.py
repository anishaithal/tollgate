
from fastapi import FastAPI

app = FastAPI()

@app.get("/")
def home():
    return {
        "message": "Welcome to the Dummy Backend!",
        "status": "running"
    }

@app.get("/products")
def get_products():
    return {
        "products": [
            {"id": 1, "name": "Laptop"},
            {"id": 2, "name": "Keyboard"},
            {"id": 3, "name": "Mouse"}
        ]
    }
from fastapi import Request

@app.get("/debug")
def debug_request(request: Request):
    return {
        "path": request.url.path,
        "query_params": dict(request.query_params)
    }
from fastapi import Request

@app.api_route("/echo", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def echo(request: Request):
    body = await request.body()

    return {
        "method": request.method,
        "body": body.decode("utf-8"),
        "content_type": request.headers.get("content-type")
    }
import asyncio

@app.get("/slow")
async def slow_endpoint():
    await asyncio.sleep(7)
    return {"message": "Slow response completed"}

from fastapi.responses import JSONResponse

@app.get("/headers-test")
async def headers_test(request: Request):
    return JSONResponse(
        content={
            "authorization": request.headers.get("authorization"),
            "request_id": request.headers.get("x-request-id")
        },
        headers={
            "X-Backend-Service": "dummy-backend",
            "Cache-Control": "no-store"
        }
    )

import gzip
import json as _json
from fastapi.responses import Response as RawResponse


@app.get("/cookies")
async def cookies():
    # Two Set-Cookie headers: they must stay separate lines, since
    # cookie values can contain commas and cannot be comma-joined.
    response = JSONResponse(content={"cookies": 2})
    response.set_cookie("session", "abc123", httponly=True)
    response.set_cookie("theme", "dark")
    return response


@app.get("/gzip")
async def gzipped():
    # A compressed body, as a real backend would send to a client that
    # accepts gzip.
    body = gzip.compress(_json.dumps({"compressed": True}).encode())
    return RawResponse(
        content=body,
        media_type="application/json",
        headers={"Content-Encoding": "gzip"},
    )
