"""
Unit tests for the error format (TEST_CASES.md U0.4 to U0.8).

Uses a tiny throwaway app with the real error handlers, so we can add
routes that fail in specific ways without touching the real API.
"""

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from app.errors import AppError, register_error_handlers


class Item(BaseModel):
    name: str
    quantity: int


def build_app() -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/app-error")
    async def app_error():
        raise AppError(404, "ORDER_NOT_FOUND", "Order not found", {"id": "x"})

    @app.post("/items")
    async def create_item(item: Item):
        return item

    @app.get("/crash")
    async def crash():
        raise RuntimeError("secret detail")

    return app


@pytest.fixture
async def client():
    # raise_app_exceptions=False: let the 500 handler respond instead of
    # re-raising the crash inside the test.
    transport = httpx.ASGITransport(app=build_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_app_error_uses_standard_format(client):  # U0.4
    response = await client.get("/app-error")
    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "ORDER_NOT_FOUND", "message": "Order not found", "details": {"id": "x"}}
    }


async def test_validation_error_lists_each_problem(client):  # U0.5
    response = await client.post("/items", json={"quantity": "lots"})
    assert response.status_code == 422

    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    fields = {problem["field"] for problem in error["details"]["errors"]}
    assert fields == {"body.name", "body.quantity"}


async def test_unknown_route_returns_not_found(client):  # U0.6
    response = await client.get("/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_wrong_method_returns_method_not_allowed(client):  # U0.7
    response = await client.delete("/app-error")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


async def test_crash_returns_internal_error_without_leaking_details(client):  # U0.8
    response = await client.get("/crash")
    assert response.status_code == 500

    error = response.json()["error"]
    assert error["code"] == "INTERNAL_ERROR"
    assert "secret detail" not in error["message"]
