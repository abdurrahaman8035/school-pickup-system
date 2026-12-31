"""Routes for switching application language (English, French, Arabic) and fetching translations."""

from typing import Optional
from urllib.parse import urlparse
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse, RedirectResponse

from app.config import get_settings
from app.i18n import (
    LANG_COOKIE_NAME,
    SUPPORTED_LANGUAGES,
    UI_TRANSLATIONS,
    get_lang_metadata,
    get_request_lang,
    normalize_lang,
)

settings = get_settings()
router = APIRouter(tags=["Internationalization (i18n)"])


def _safe_redirect_path(candidate: Optional[str], referer: Optional[str] = None) -> str:
    """Ensure redirect target is a safe local path to prevent open redirects."""
    if candidate and isinstance(candidate, str):
        cleaned = candidate.strip()
        if cleaned.startswith("/") and not cleaned.startswith("//") and "\\" not in cleaned and "://" not in cleaned:
            return cleaned
    if referer and isinstance(referer, str):
        try:
            parsed = urlparse(referer.strip())
            if parsed.path and parsed.path.startswith("/") and not parsed.path.startswith("//"):
                path_with_q = parsed.path
                if parsed.query:
                    path_with_q = f"{path_with_q}?{parsed.query}"
                return path_with_q
        except Exception:
            pass
    return "/"


@router.get("/i18n/set-language")
@router.post("/i18n/set-language")
@router.get("/set-language")
@router.post("/set-language")
async def set_language(
    request: Request,
    lang: Optional[str] = None,
    next: Optional[str] = None
):
    """
    Switch the user's active language ('en', 'fr', or 'ar'), persist it in a cookie,
    and either redirect back to the current page or return JSON.
    """
    is_json = (
        request.headers.get("accept", "").startswith("application/json")
        or request.headers.get("content-type", "").startswith("application/json")
    )

    selected_lang = lang
    redirect_to = next

    if request.method == "POST":
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                body = await request.json()
                selected_lang = selected_lang or body.get("lang") or body.get("language")
                redirect_to = redirect_to or body.get("next")
            except Exception:
                pass
        else:
            try:
                form = await request.form()
                selected_lang = selected_lang or form.get("lang") or form.get("language")
                redirect_to = redirect_to or form.get("next")
            except Exception:
                pass

    norm_lang = normalize_lang(selected_lang)
    meta = get_lang_metadata(norm_lang)

    if is_json:
        resp = JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "success",
                "lang": norm_lang,
                "dir": meta["dir"],
                "language": meta,
            }
        )
    else:
        dest = _safe_redirect_path(redirect_to, request.headers.get("referer"))
        resp = RedirectResponse(url=dest, status_code=status.HTTP_303_SEE_OTHER)

    resp.set_cookie(
        key=LANG_COOKIE_NAME,
        value=norm_lang,
        max_age=365 * 86400,
        httponly=False,
        samesite="lax",
        secure=settings.SESSION_SECURE_COOKIE,
        path="/"
    )
    return resp


@router.get("/api/i18n/translations")
def get_translations(request: Request, lang: Optional[str] = None):
    """Return supported languages and translation dictionary for the active or requested language."""
    active_lang = normalize_lang(lang) if lang else get_request_lang(request)
    meta = get_lang_metadata(active_lang)
    return {
        "current_lang": active_lang,
        "dir": meta["dir"],
        "language": meta,
        "supported_languages": SUPPORTED_LANGUAGES,
        "translations": UI_TRANSLATIONS.get(active_lang, {}),
    }
