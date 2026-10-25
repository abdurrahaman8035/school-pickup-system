"""Automated tests for health check and security headers."""

from fastapi.testclient import TestClient


def test_health_check_endpoint(client: TestClient):
    """Verify that GET /api/health returns 200 OK and expected JSON payload."""
    response = client.get("/api/health")
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "healthy"
    assert "app" in data
    assert "version" in data
    assert "environment" in data
    assert "timestamp" in data


def test_security_headers_enforced(client: TestClient):
    """Verify standard security defense-in-depth headers are present on responses."""
    response = client.get("/api/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-xss-protection"] == "1; mode=block"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_root_endpoint(client: TestClient):
    """Verify root endpoint returns welcome metadata when requesting JSON."""
    response = client.get("/", headers={"Accept": "application/json"})
    assert response.status_code == 200
    data = response.json()
    assert "message" in data
    assert data["health_check"] == "/api/health"
