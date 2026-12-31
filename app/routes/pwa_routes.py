"""Progressive Web App (PWA) routes for Web App Manifest, Service Worker (/sw.js), and Parent Offline Passes (/offline)."""

import os
from typing import Optional
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from app.dependencies import get_current_user_optional
from app.models.user import User, UserRole
from app.templating import templates

router = APIRouter(tags=["Progressive Web App (PWA) & Offline Support"])

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")


def _normalize_role(current_user: Optional[User]) -> Optional[str]:
    """Return normalized string role name for the current user or None if unauthenticated."""
    if not current_user or not getattr(current_user, "role", None):
        return None
    role = current_user.role
    return role.value if hasattr(role, "value") else str(role)


@router.get("/manifest.json", include_in_schema=True)
@router.get("/manifest.webmanifest", include_in_schema=False)
def web_app_manifest(
    request: Request,
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """Serve W3C Web App Manifest with tenant school branding."""
    app_name = "SafePik — School Drop-Off & Pickup Management"
    short_name = "SafePik"
    start_url = "/"

    school = current_user.display_school if current_user else None
    if school and getattr(school, "name", None):
        app_name = f"{school.name} • SafePik"
        short_name = (school.code or school.name)[:15]

    icons = [
        {
            "src": "/static/icons/icon-192.png",
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "any"
        },
        {
            "src": "/static/icons/icon-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any"
        },
        {
            "src": "/static/icons/icon-maskable-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "maskable"
        },
        {
            "src": "/static/icons/icon.svg",
            "sizes": "any",
            "type": "image/svg+xml",
            "purpose": "any"
        }
    ]

    shortcuts = [
        {
            "name": "My Children",
            "short_name": "My Children",
            "description": "View children attendance status and generate QR passes",
            "url": "/parent/dashboard",
            "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"}]
        },
        {
            "name": "Offline Passes",
            "short_name": "Offline Passes",
            "description": "Access saved QR passes offline on your phone",
            "url": "/offline",
            "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"}]
        }
    ]

    manifest_data = {
        "id": "/",
        "name": app_name,
        "short_name": short_name,
        "description": "Every Child. Safely Accounted For. Secure school drop-off, parent QR pickup pass verification, and real-time gate attendance.",
        "start_url": start_url,
        "scope": "/",
        "display": "standalone",
        "display_override": ["window-controls-overlay", "standalone", "minimal-ui"],
        "orientation": "portrait-primary",
        "background_color": "#0f172a",
        "theme_color": "#4f46e5",
        "dir": "ltr",
        "lang": "en",
        "categories": ["education", "security", "productivity", "utilities"],
        "prefer_related_applications": False,
        "icons": icons,
        "shortcuts": shortcuts
    }

    return JSONResponse(
        content=manifest_data,
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache, private"}
    )


@router.get("/sw.js", include_in_schema=False)
def service_worker_script():
    """Serve the root-scoped Service Worker JavaScript file."""
    sw_path = os.path.join(STATIC_DIR, "sw.js")
    return FileResponse(
        path=sw_path,
        media_type="application/javascript; charset=utf-8",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache, must-revalidate"
        }
    )


@router.get("/offline", response_class=HTMLResponse)
def offline_center_page(
    request: Request,
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """
    Render the Saved Offline QR Passes page for Parents.
    School Admin, Gate Staff, and Super Admin do not use the Offline Center and are redirected to their dashboards.
    """
    role_str = _normalize_role(current_user)
    if role_str == UserRole.SCHOOL_ADMIN.value:
        return RedirectResponse(url="/admin/dashboard", status_code=303)
    if role_str == UserRole.STAFF.value:
        return RedirectResponse(url="/staff/dashboard", status_code=303)
    if role_str == UserRole.SUPER_ADMIN.value:
        return RedirectResponse(url="/platform/dashboard", status_code=303)

    return templates.TemplateResponse(
        request=request,
        name="offline.html",
        context={
            "current_user": current_user,
        }
    )
