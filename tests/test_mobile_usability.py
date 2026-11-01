"""Automated tests for Milestone 12: Mobile responsiveness, viewport tags, touch targets, and Android compatibility."""

import pytest
from fastapi.testclient import TestClient


def test_mobile_viewport_and_touch_targets(client: TestClient):
    """Verify that all user-facing views contain responsive mobile viewport tags."""
    # 1. Login View
    login_resp = client.get("/auth/login")
    assert login_resp.status_code == 200
    assert 'name="viewport"' in login_resp.text
    assert "width=device-width" in login_resp.text

    # 2. Parent Dashboard
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    parent_resp = client.get("/parent/dashboard")
    assert parent_resp.status_code == 200
    assert "btn-touch" in parent_resp.text
    assert 'name="viewport"' in parent_resp.text

    # 3. Staff Scanner Mode
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    scanner_resp = client.get("/staff/scanner/dropoff")
    assert scanner_resp.status_code == 200
    assert 'name="viewport"' in scanner_resp.text
    assert "html5-qrcode" in scanner_resp.text
    assert "Manual Token Entry" in scanner_resp.text


def test_parent_qr_display_android_optimizations(client: TestClient):
    """Verify parent QR display page contains Screen Wake Lock API and high-contrast sizing."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    qr_page_resp = client.get("/parent/qr/generate?student_id=1&purpose=DROP_OFF")
    assert qr_page_resp.status_code == 200
    content = qr_page_resp.text

    # Screen Wake Lock API verification
    assert "wakeLock" in content
    assert "navigator.wakeLock.request('screen')" in content or 'navigator.wakeLock.request("screen")' in content

    # High-contrast QR sizing & full-screen controls
    assert "btnFullscreen" in content
    assert "qrContainer" in content
    assert "countdownTimer" in content
    assert "Display Tip" in content


def test_permissions_policy_camera_header_for_mobile_browsers(client: TestClient):
    """Verify Permissions-Policy HTTP header explicitly allows camera access on Android browsers."""
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert "Permissions-Policy" in resp.headers
    perm_policy = resp.headers["Permissions-Policy"]
    assert "camera=(self)" in perm_policy
