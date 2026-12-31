"""Automated tests for language support and verification that language switchers are removed from menus and login page."""

from fastapi.testclient import TestClient
from app.i18n import LANG_COOKIE_NAME


def test_default_language_is_english_ltr_and_login_switcher_removed(client: TestClient):
    """Verify default language is English (en) with LTR direction and language switcher is removed from login page."""
    client.cookies.clear()
    resp = client.get("/auth/login")
    assert resp.status_code == 200
    assert resp.headers.get("Content-Language") == "en"
    assert '<html lang="en" dir="ltr">' in resp.text
    assert 'id="loginLanguageSwitcher"' not in resp.text
    assert 'data-lang-switch=' not in resp.text


def test_switch_language_to_french_and_arabic_rtl(client: TestClient):
    """Verify i18n routes and RTL/LTR direction handling remain functional."""
    client.cookies.clear()

    # 1. Switch to French via GET /i18n/set-language
    fr_switch = client.get("/i18n/set-language?lang=fr&next=/auth/login", follow_redirects=False)
    assert fr_switch.status_code == 303
    assert fr_switch.headers["location"] == "/auth/login"
    assert fr_switch.cookies.get(LANG_COOKIE_NAME) == "fr"

    fr_page = client.get("/auth/login")
    assert fr_page.status_code == 200
    assert fr_page.headers.get("Content-Language") == "fr"
    assert '<html lang="fr" dir="ltr">' in fr_page.text

    # 2. Switch to Arabic via GET /i18n/set-language -> must set dir="rtl"
    ar_switch = client.get("/i18n/set-language?lang=ar&next=/auth/login/GWA-LAGOS", follow_redirects=False)
    assert ar_switch.status_code == 303
    assert ar_switch.headers["location"] == "/auth/login/GWA-LAGOS"
    assert ar_switch.cookies.get(LANG_COOKIE_NAME) == "ar"

    ar_page = client.get("/auth/login/GWA-LAGOS")
    assert ar_page.status_code == 200
    assert ar_page.headers.get("Content-Language") == "ar"
    assert '<html lang="ar" dir="rtl">' in ar_page.text

    # 3. Switch back to English via POST JSON
    en_json = client.post(
        "/i18n/set-language",
        json={"lang": "en"},
        headers={"Accept": "application/json"}
    )
    assert en_json.status_code == 200
    data = en_json.json()
    assert data["lang"] == "en"
    assert data["dir"] == "ltr"
    assert client.cookies.get(LANG_COOKIE_NAME) == "en"


def test_navbar_and_sidebar_language_switchers_removed_on_dashboards(client: TestClient):
    """Verify language switchers are removed from top navbar and sidebar across authenticated portals."""
    client.cookies.clear()
    login_resp = client.post(
        "/auth/login",
        json={"email": "admin@greenwood.edu.ng", "password": "Password123!"}
    )
    assert login_resp.status_code == 200

    dash = client.get("/admin/dashboard")
    assert dash.status_code == 200
    assert 'id="navbarLanguageSwitcher"' not in dash.text
    assert 'id="sidebarLanguageSwitcher"' not in dash.text
    assert 'data-lang-switch=' not in dash.text


def test_i18n_translations_api_and_open_redirect_protection(client: TestClient):
    """Verify /api/i18n/translations endpoint and open-redirect protection on /i18n/set-language."""
    fr_api = client.get("/api/i18n/translations?lang=fr")
    assert fr_api.status_code == 200
    fr_data = fr_api.json()
    assert fr_data["current_lang"] == "fr"
    assert fr_data["dir"] == "ltr"
    assert fr_data["translations"]["Dashboard"] == "Tableau de bord"
    assert fr_data["translations"]["Sign Out"] == "Déconnexion"

    ar_api = client.get("/api/i18n/translations?lang=ar")
    assert ar_api.status_code == 200
    ar_data = ar_api.json()
    assert ar_data["current_lang"] == "ar"
    assert ar_data["dir"] == "rtl"
    assert ar_data["translations"]["Dashboard"] == "لوحة التحكم"
    assert ar_data["translations"]["Sign Out"] == "تسجيل الخروج"

    # Malicious external redirect URL must be sanitized to "/"
    redir = client.get("/i18n/set-language?lang=en&next=//evil.example.com/phish", follow_redirects=False)
    assert redir.status_code == 303
    assert redir.headers["location"] == "/"
