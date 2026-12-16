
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