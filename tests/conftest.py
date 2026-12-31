"""Pytest configuration and shared test fixtures."""

import os
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

# 1. Direct all automated test runs to an isolated test database (test_school_pickup.db)
# and isolated settings file (test_platform_settings.json)
# This completely protects the live database (school_pickup.db) and platform settings so user changes are permanent!
TEST_DB_FILE = Path("./test_school_pickup.db").resolve()
TEST_SETTINGS_FILE = Path("./test_platform_settings.json").resolve()
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB_FILE.as_posix()}"
os.environ["ENVIRONMENT"] = "testing"

from app.config import get_settings
get_settings.cache_clear()

from app.database import engine, SessionLocal
from app.models.base import Base
from scripts.seed_data import seed_database
from app.main import app


@pytest.fixture(scope="session", autouse=True)
def initialize_test_database():
    """Initialize a dedicated, clean test database once for the test session."""
    # Ensure fresh schema and seed data in test_school_pickup.db
    seed_database(reset=True)
    yield
    # Clean up test database file and test settings after all tests finish
    if TEST_DB_FILE.exists():
        try:
            TEST_DB_FILE.unlink()
        except OSError:
            pass
    if TEST_SETTINGS_FILE.exists():
        try:
            TEST_SETTINGS_FILE.unlink()
        except OSError:
            pass


@pytest.fixture(scope="function")
def client():
    """Create a fresh test client instance with clean session cookies for each test."""
    with TestClient(app) as test_client:
        yield test_client
