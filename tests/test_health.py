"""Integration tests for health and docs (TEST_CASES.md I0.1, I0.2). Needs docker-compose up."""


async def test_health_reports_database_and_redis_ok(client):  # I0.1
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok", "redis": "ok"}


async def test_openapi_docs_are_served(client):  # I0.2
    docs = await client.get("/docs")
    assert docs.status_code == 200

    spec = await client.get("/openapi.json")
    assert spec.status_code == 200
    assert spec.json()["info"]["title"] == "Tomato API"
