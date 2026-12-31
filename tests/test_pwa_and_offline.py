"""Automated verification tests for Progressive Web App (PWA), Parent Offline Passes, Auto-Sync, and Role Restrictions."""


def test_web_app_manifest_endpoint(client):
    """Verify /manifest.json returns valid W3C Web App Manifest with icons and shortcuts."""
    res = client.get("/manifest.json")
    assert res.status_code == 200
    assert "application/manifest+json" in res.headers.get("content-type", "")
    data = res.json()
    assert data["display"] == "standalone"
    assert data["start_url"] == "/"
    assert data["scope"] == "/"
    assert data["theme_color"] == "#4f46e5"
    icon_srcs = {i["src"] for i in data["icons"]}
    assert "/static/icons/icon-192.png" in icon_srcs
    assert "/static/icons/icon-512.png" in icon_srcs
    assert "/static/icons/icon-maskable-512.png" in icon_srcs
    assert "/static/icons/icon.svg" in icon_srcs
    shortcut_urls = {s["url"] for s in data["shortcuts"]}
    assert "/parent/dashboard" in shortcut_urls
    assert "/offline" in shortcut_urls


def test_service_worker_endpoint(client):
    """Verify /sw.js is served at root scope with Service-Worker-Allowed header."""
    res = client.get("/sw.js")
    assert res.status_code == 200
    assert "javascript" in res.headers.get("content-type", "")
    assert res.headers.get("service-worker-allowed") == "/"
    assert "no-cache" in res.headers.get("cache-control", "")
    assert "safepik-pwa-v1" in res.text
    assert "networkFirstNavigation" in res.text
    assert "SYNC_OFFLINE_QUEUE" in res.text


def test_offline_passes_page_and_quick_portal_access_removed(client):
    """Verify /offline renders Saved Offline QR Passes for Parents and Quick Portal Access is completely removed."""
    client.cookies.clear()
    res = client.get("/offline")
    assert res.status_code == 200
    assert "Saved Offline QR Passes" in res.text
    assert "Saved QR Passes (Offline Vault)" in res.text
    assert 'id="savedPassesContainer"' in res.text
    assert "Quick Portal Access" not in res.text


def test_offline_center_removed_from_school_admin_and_gate_staff(client):
    """Verify Offline Center is removed from School Admin and Gate Staff menus and /offline redirects them."""
    # 1. School Admin
    client.cookies.clear()
    login_admin = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_admin.status_code == 200
    admin_dash = client.get("/admin/dashboard")
    assert admin_dash.status_code == 200
    assert 'href="/offline"' not in admin_dash.text
    assert "Offline Center" not in admin_dash.text
    assert "Quick Portal Access" not in admin_dash.text

    offline_admin = client.get("/offline", follow_redirects=False)
    assert offline_admin.status_code == 303
    assert offline_admin.headers["location"] == "/admin/dashboard"

    # 2. Gate Staff
    client.cookies.clear()
    login_staff = client.post(
        "/auth/login",
        json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_staff.status_code == 200
    staff_dash = client.get("/staff/dashboard")
    assert staff_dash.status_code == 200
    assert 'href="/offline"' not in staff_dash.text
    assert "Offline Center" not in staff_dash.text
    assert "Quick Portal Access" not in staff_dash.text

    offline_staff = client.get("/offline", follow_redirects=False)
    assert offline_staff.status_code == 303
    assert offline_staff.headers["location"] == "/staff/dashboard"

    # 3. Parent HAS access to Offline Passes
    client.cookies.clear()
    login_parent = client.post(
        "/auth/login",
        json={"email": "funke.adeyemi@example.ng", "password": "Password123!"}
    )
    assert login_parent.status_code == 200
    parent_dash = client.get("/parent/dashboard")
    assert parent_dash.status_code == 200
    assert 'href="/offline"' in parent_dash.text
    assert "Quick Portal Access" not in parent_dash.text

    offline_parent = client.get("/offline", follow_redirects=False)
    assert offline_parent.status_code == 200
    assert "Saved Offline QR Passes" in offline_parent.text
    assert "Quick Portal Access" not in offline_parent.text


def test_pwa_static_icons_and_auto_sync_on_page_open(client):
    """Verify all PWA icons and client-side auto-sync on page open are configured."""
    assets = [
        "/static/icons/icon.svg",
        "/static/icons/icon-192.png",
        "/static/icons/icon-512.png",
        "/static/icons/icon-maskable-512.png",
        "/static/icons/apple-touch-icon.png",
        "/static/js/pwa-offline.js",
        "/static/manifest.json",
    ]
    for path in assets:
        res = client.get(path)
        assert res.status_code == 200, f"Asset {path} failed with {res.status_code}"

    js_res = client.get("/static/js/pwa-offline.js")
    assert "autoSyncOnPageOpen" in js_res.text
    assert 'window.addEventListener("pageshow"' in js_res.text
    assert 'document.addEventListener("visibilitychange"' in js_res.text
    assert 'fetch("/parent/children"' in js_res.text


def test_login_page_phone_pwa_installation_functionality(client):
    """Verify /auth/login includes PWA meta tags, phone install card, mobile bottom sheet, and no language switcher."""
    client.cookies.clear()
    res = client.get("/auth/login")
    assert res.status_code == 200
    html = res.text

    # 1. PWA head meta tags and manifest link
    assert '<link rel="manifest" href="/manifest.json">' in html
    assert '<meta name="theme-color" content="#4f46e5">' in html
    assert '<meta name="apple-mobile-web-app-capable" content="yes">' in html
    assert '<link rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png">' in html

    # 2. Login page PWA Install Card & buttons
    assert 'id="loginPwaInstallCard"' in html
    assert 'id="loginInstallPwaBtn"' in html
    assert 'id="loginTopInstallPwaBtn"' in html
    assert "Install App on Phone" in html

    # 3. Mobile Bottom-Sheet Install Prompt on Login Page
    assert 'id="loginMobileInstallSheet"' in html
    assert 'id="loginSheetInstallNowBtn"' in html
    assert 'id="loginSheetDismissBtn"' in html

    # 4. Phone Installation Instructions Modal (Android & iOS Safari guides)
    assert 'id="pwaInstallInstructionsModal"' in html
    assert 'id="pwaAndroidInstallGuide"' in html
    assert 'id="pwaIosInstallGuide"' in html

    # 5. Language switcher and Offline Passes button removed from login page
    assert 'id="loginLanguageSwitcher"' not in html
    assert 'id="navbarLanguageSwitcher"' not in html
    assert 'id="sidebarLanguageSwitcher"' not in html
    assert 'href="/offline"' not in html
    assert "Offline Passes" not in html
