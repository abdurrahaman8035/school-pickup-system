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

    # Verify brand logo is SafePik and zero SaaS text
    assert "SafePik" in admin_text
    assert "SaaS" not in admin_text

    # Verify school brand/logo title is displayed on mobile offcanvas header instead of SafePik
    assert "Greenwood Academy" in admin_text
    assert "School Admin Portal" in admin_text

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
    assert "Greenwood Academy" in staff_resp.text
    assert "Staff Portal" in staff_resp.text

    # Test Parent Dashboard
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    parent_resp = client.get("/parent/dashboard")
    assert parent_resp.status_code == 200
    assert 'id="sidebarResponsiveMenu"' in parent_resp.text
    assert "Greenwood Academy" in parent_resp.text
    assert "Parent &amp; Guardian Portal" in parent_resp.text or "Parent & Guardian Portal" in parent_resp.text

    # Test Super Admin Platform Dashboard (Super Admin uses SafePik Platform Administration)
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
    assert "Platform Administration" in platform_resp.text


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

        # 4. Platform Super Admin (Not a school dashboard - retains platform brand SafePik)
        client.get("/auth/logout")
        client.post(
            "/auth/login",
            json={"email": "superadmin@schoolpickup.local", "password": "Password123!"}
        )
        plat_resp = client.get("/platform/dashboard")
        assert plat_resp.status_code == 200
        plat_html = plat_resp.text
        assert "SafePik" in plat_html
        assert "bi-shield-check" in plat_html

    finally:
        db2 = SessionLocal()
        greenwood2 = db2.query(School).filter(School.code == "GWA-LAGOS").first()
        if greenwood2:
            greenwood2.logo_url = orig_logo
            db2.commit()
        db2.close()


def test_parent_dashboard_responsive_design(client: TestClient):
    """Verify Parent Dashboard responsiveness, mobile nav pills, batch actions grid, and touch targets."""
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    resp = client.get("/parent/dashboard")
    assert resp.status_code == 200
    html = resp.text

    # Mobile viewport metadata
    assert 'name="viewport"' in html
    assert "width=device-width" in html

    # Responsive parent styles
    assert ".parent-nav-pills" in html
    assert ".parent-welcome-banner" in html
    assert ".batch-selection-container" in html
    assert ".child-card" in html
    assert ".btn-touch" in html

    # Media query breakpoints for mobile devices
    assert "@media (max-width: 575.98px)" in html
    assert "@media (max-width: 767.98px)" in html

    # Touch-friendly classes in rendered markup
    assert "parent-nav-pills" in html
    assert "parent-welcome-banner" in html
    assert "child-card" in html
    assert "child-name-heading" in html
    assert "child-attendance-badge" in html
    assert "btn-touch" in html


def test_school_logos_properly_fill_image_frames(client: TestClient):
    """Verify that school logos across all portals use dedicated frames and fill them properly without distortion."""
    from app.database import SessionLocal
    from app.models.school import School

    db = SessionLocal()
    greenwood = db.query(School).filter(School.code == "GWA-LAGOS").first()
    orig_logo = greenwood.logo_url
    greenwood.logo_url = "/static/uploads/logos/greenwood_crest.png"
    db.commit()
    db.close()

    try:
        # 1. Login page with school code
        client.get("/auth/logout")
        login_resp = client.get("/auth/login/GWA-LAGOS")
        assert login_resp.status_code == 200
        login_html = login_resp.text
        assert "school-logo-frame" in login_html
        assert "school-logo-img" in login_html
        assert "object-fit: cover" in login_html

        # 2. School Admin Dashboard
        client.post(
            "/auth/login",
            json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
        )
        admin_resp = client.get("/admin/dashboard")
        assert admin_resp.status_code == 200
        admin_html = admin_resp.text
        assert "school-logo-frame" in admin_html
        assert "school-logo-img" in admin_html

        # 3. Staff Hub & Teacher Dashboard
        client.get("/auth/logout")
        client.post(
            "/auth/login",
            json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
        )
        staff_resp = client.get("/staff/dashboard")
        assert staff_resp.status_code == 200
        assert "school-logo-frame" in staff_resp.text
        assert "school-logo-img" in staff_resp.text

        teacher_resp = client.get("/staff/teacher-dashboard")
        assert teacher_resp.status_code == 200
        assert "school-logo-frame" in teacher_resp.text
        assert "school-logo-img" in teacher_resp.text

        # 4. Parent Dashboard
        client.get("/auth/logout")
        client.post(
            "/auth/login",
            json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
        )
        parent_resp = client.get("/parent/dashboard")
        assert parent_resp.status_code == 200
        parent_html = parent_resp.text
        assert "school-logo-frame" in parent_html
        assert "school-logo-img" in parent_html

    finally:
        db2 = SessionLocal()
        greenwood2 = db2.query(School).filter(School.code == "GWA-LAGOS").first()
        if greenwood2:
            greenwood2.logo_url = orig_logo
            db2.commit()
        db2.close()


def test_qr_dropoff_and_pickup_mobile_responsiveness(client: TestClient):
    """
    Verify responsiveness features on QR drop-off and pickup pages:
    - Staff scanner includes touch-friendly flip camera button, responsive reader clamp, and btn-touch confirmation actions.
    - Parent QR pass includes responsive container sizing, universal fullscreen styling, and touch-target controls.
    """
    # 1. Staff Drop-Off Scanner
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    scanner_drop = client.get("/staff/scanner/dropoff")
    assert scanner_drop.status_code == 200
    drop_html = scanner_drop.text
    assert 'id="reader"' in drop_html
    assert 'id="btnFlipCamera"' in drop_html
    assert "scanner-touch-control" in drop_html
    assert 'id="btnConfirmArrival"' in drop_html
    assert "btn-touch" in drop_html

    # 2. Staff Pick-Up Scanner
    scanner_pick = client.get("/staff/scanner/pickup")
    assert scanner_pick.status_code == 200
    pick_html = scanner_pick.text
    assert 'id="reader"' in pick_html
    assert 'id="btnFlipCamera"' in pick_html
    assert "scanner-touch-control" in pick_html
    assert 'id="btnConfirmPickup"' in pick_html
    assert "btn-touch" in pick_html

    # 3. Parent QR Drop-Off & Pickup View
    client.get("/auth/logout")
    client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    parent_qr = client.get("/parent/qr/generate?student_id=1&purpose=DROP_OFF")
    assert parent_qr.status_code == 200
    p_html = parent_qr.text
    assert "qr-container-responsive" in p_html
    assert "is-fullscreen" in p_html
    assert "qr-pass-card" in p_html
    assert 'id="btnFullscreen"' in p_html
    assert 'id="btnRegeneratePass"' in p_html
    assert "btn-touch" in p_html




