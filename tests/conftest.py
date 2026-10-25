"""Pytest configuration and shared test fixtures."""

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="session")
def client():
    """Create a test client instance for HTTP tests."""
    with TestClient(app) as test_client:
        yield test_client
