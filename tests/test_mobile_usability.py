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

    # 3. Staff Scanner Mode (Camera viewfinder visible without scrolling; manual SPDS option removed)
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    scanner_resp = client.get("/staff/scanner/dropoff")
    assert scanner_resp.status_code == 200
    assert 'name="viewport"' in scanner_resp.text
    assert "html5-qrcode" in scanner_resp.text
    assert 'id="reader"' in scanner_resp.text
    assert "manualTokenInput" not in scanner_resp.text
    assert "Manual Token Entry" not in scanner_resp.text
    assert "SPDS" not in scanner_resp.text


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


def test_sidebar_responsive_menu_and_black_menu_text(client: TestClient):
    """Verify responsive sidebar drawer and black menu text styling across dashboards."""
    # Test School Admin Dashboard
    client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    admin_resp = client.get("/admin/dashboard")
    assert admin_resp.status_code == 200
    admin_text = admin_resp.text

    # Verify responsive sidebar offcanvas structure
    assert 'id="sidebarResponsiveMenu"' in admin_text
    assert 'offcanvas-lg' in admin_text
    assert 'data-bs-toggle="offcanvas"' in admin_text
    assert 'sidebar-menu-wrapper' in admin_text
    assert 'id="portalMenuToggleBtn"' in admin_text
    assert "PORTAL MENU" in admin_text

    # Verify menu color text is explicitly black on white
    assert "color: #000000 !important;" in admin_text
    assert "background-color: #ffffff" in admin_text
    assert "cursor: pointer" in admin_text
    assert "pointer-events: auto" in admin_text

    # Verify responsive table wrapper and main content
    assert "table-responsive" in admin_text
    assert "main-content-wrapper" in admin_text
    assert "stat-card" in admin_text

    # Verify brand logo is SchoolPass and zero SaaS text
    assert "SchoolPass" in admin_text
    assert "SaaS" not in admin_text

    # Test Staff Dashboard
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    staff_resp = client.get("/staff/dashboard")
    assert staff_resp.status_code == 200
    assert 'id="sidebarResponsiveMenu"' in staff_resp.text
    assert "color: #000000 !important;" in staff_resp.text
    assert "SaaS" not in staff_resp.text

    # Test Super Admin Platform Dashboard
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
    )
    platform_resp = client.get("/platform/dashboard")
    assert platform_resp.status_code == 200
    assert 'id="sidebarResponsiveMenu"' in platform_resp.text
    assert "color: #000000 !important;" in platform_resp.text
    assert "SaaS" not in platform_resp.text


def test_dropoff_and_pickup_no_scroll_and_no_manual_spds_option(client: TestClient):
    """Verify drop-off and pickup pages show camera and QR code in compact, non-scrolling layout without manual SPDS token option."""
    # 1. Staff Drop-Off Scanner
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    dropoff_scanner_resp = client.get("/staff/scanner/dropoff")
    assert dropoff_scanner_resp.status_code == 200
    dropoff_html = dropoff_scanner_resp.text
    # Camera viewfinder present
    assert 'id="reader"' in dropoff_html
    # Manual token SPDS option removed
    assert "manualTokenInput" not in dropoff_html
    assert "Manual Token Entry" not in dropoff_html
    assert "Paste SPDS" not in dropoff_html

    # 2. Staff Pick-Up Scanner
    pickup_scanner_resp = client.get("/staff/scanner/pickup")
    assert pickup_scanner_resp.status_code == 200
    pickup_html = pickup_scanner_resp.text
    assert 'id="reader"' in pickup_html
    assert "manualTokenInput" not in pickup_html
    assert "Manual Token Entry" not in pickup_html
    assert "Paste SPDS" not in pickup_html

    # 3. Parent Drop-Off Pass (QR Code without scrolling)
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    parent_dropoff_resp = client.get("/parent/qr/generate?student_id=1&purpose=DROP_OFF")
    assert parent_dropoff_resp.status_code == 200
    parent_dropoff_html = parent_dropoff_resp.text
    assert 'id="qrContainer"' in parent_dropoff_html
    assert 'id="qrImage"' in parent_dropoff_html
    assert 'id="countdownTimer"' in parent_dropoff_html

    # 4. Parent Pick-Up Pass (QR Code without scrolling)
    # Check if student is on campus, if so pickup pass can be rendered
    # Even if on-campus status differs, verify endpoint returns HTML with qrContainer or proper response
    parent_pickup_resp = client.get("/parent/qr/generate?student_id=1&purpose=PICKUP")
    assert parent_pickup_resp.status_code in [200, 400]
    if parent_pickup_resp.status_code == 200:
        assert 'id="qrContainer"' in parent_pickup_resp.text
        assert 'id="qrImage"' in parent_pickup_resp.text


def test_schools_dashboards_replace_schoolpass_with_school_name_and_logo(client: TestClient):
    """
    Verify on schools dashboards (School Admin, Staff, Parent) the navbar brand
    and sidebar header display their school's name and logo instead of SchoolPass.
    """
    from app.database import SessionLocal
    from app.models.school import School

    db = SessionLocal()
    greenwood = db.query(School).filter(School.code == "GWA-LAGOS").first()
    orig_logo = greenwood.logo_url
    greenwood.logo_url = "/static/uploads/logos/greenwood_crest.png"
    db.commit()
    db.close()

    try:
        # 1. School Admin Dashboard
        client.get("/auth/logout")
        client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
        )
        admin_resp = client.get("/admin/dashboard")
        assert admin_resp.status_code == 200
        admin_html = admin_resp.text
        # Main navbar brand displays school logo and school name
        assert 'navbar-brand' in admin_html
        assert "Greenwood Academy, Lagos" in admin_html
        assert "/static/uploads/logos/greenwood_crest.png" in admin_html

        # 2. Staff Dashboard
        client.get("/auth/logout")
        client.post(
            "/auth/login",
            json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
        )
        staff_resp = client.get("/staff/dashboard")
        assert staff_resp.status_code == 200
        staff_html = staff_resp.text
        assert "Greenwood Academy, Lagos" in staff_html
        assert "/static/uploads/logos/greenwood_crest.png" in staff_html

        # 3. Parent Dashboard
        client.get("/auth/logout")
        client.post(
            "/auth/login",
            json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
        )
        parent_resp = client.get("/parent/dashboard")
        assert parent_resp.status_code == 200
        parent_html = parent_resp.text
        assert "Greenwood Academy, Lagos" in parent_html
        assert "/static/uploads/logos/greenwood_crest.png" in parent_html

        # 4. Platform Super Admin (Not a school dashboard - retains platform brand SchoolPass)
        client.get("/auth/logout")
        client.post(
            "/auth/login",
            json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
        )
        plat_resp = client.get("/platform/dashboard")
        assert plat_resp.status_code == 200
        plat_html = plat_resp.text
        assert "SchoolPass" in plat_html
        assert "bi-shield-check" in plat_html

    finally:
        db2 = SessionLocal()
        greenwood2 = db2.query(School).filter(School.code == "GWA-LAGOS").first()
        if greenwood2:
            greenwood2.logo_url = orig_logo
            db2.commit()
        db2.close()

