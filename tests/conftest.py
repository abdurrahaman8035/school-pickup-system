"""Pytest configuration and shared test fixtures."""

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="function")
def client():
    """Create a fresh test client instance with clean session cookies for each test."""
    with TestClient(app) as test_client:
        yield test_client
