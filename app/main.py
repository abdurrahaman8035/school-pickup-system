"""FastAPI application entry point with security middleware, authentication, and routers."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import os
from typing import Optional

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.dependencies import get_current_user_optional
from app.i18n import LANG_COOKIE_NAME, SUPPORTED_LANGUAGES, get_lang_metadata, get_request_lang
from app.models.user import User
from app.routes import auth, parent, staff, admin, platform, api_scanner, account, i18n_routes, pwa_routes
from app.wsgi import create_wsgi_app

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("school_pickup")
settings = get_settings()


async def _periodic_auto_suspend_worker():
    """Background worker that continuously sweeps and auto-suspends schools reaching end of period."""
    while True:
        try:
            await asyncio.sleep(60)
            from app.database import SessionLocal
            from app.services.subscription_service import SubscriptionService
            with SessionLocal() as db:
                SubscriptionService.auto_suspend_used_up_schools(db)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("Periodic auto-suspend background worker error: %s", e)


async def _periodic_invoice_due_reminder_worker():
    """Background worker that checks and dispatches unpaid invoice reminders (7d and 3d before due date)."""
    while True:
        try:
            # Check periodically (every 1 hour)
            await asyncio.sleep(3600)
            from app.database import SessionLocal
            from app.services.invoice_service import InvoiceService
            with SessionLocal() as db:
                InvoiceService.send_due_date_reminders(db)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("Periodic invoice due reminder worker error: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle management for startup, background monitoring, and graceful shutdown."""
    logger.info("Starting %s v%s in %s mode", settings.APP_NAME, settings.APP_VERSION, settings.ENVIRONMENT)

    # Expand AnyIO worker threadpool capacity so concurrent schools don't queue at 40 threads
    try:
        import anyio
        limiter = anyio.to_thread.current_default_thread_limiter()
        if limiter.total_tokens < 100:
            limiter.total_tokens = 100
    except Exception:
        pass
    
    # Ensure all database tables and performance indexes exist
    try:
        from app.database import engine, ensure_performance_indexes
        from app.models.base import Base
        Base.metadata.create_all(bind=engine)
        ensure_performance_indexes()
    except Exception as e:
        logger.error("Database schema check failed: %s", e)

    # Auto-suspend schools with used-up subscription plans or period ended on startup
    try:
        from app.database import SessionLocal
        from app.services.subscription_service import SubscriptionService
        with SessionLocal() as db:
            auto_suspended = SubscriptionService.auto_suspend_used_up_schools(db)
            if auto_suspended:
                logger.warning("Startup check: Auto-suspended %d school(s) with used-up subscription plans or period ended.", len(auto_suspended))
    except Exception as e:
        logger.error("Startup auto-suspend check failed: %s", e)

    worker_task = None
    reminder_task = None
    fx_warm_task = None
    if settings.ENVIRONMENT.lower() != "testing":
        worker_task = asyncio.create_task(_periodic_auto_suspend_worker())
        reminder_task = asyncio.create_task(_periodic_invoice_due_reminder_worker())
        try:
            from app.services.exchange_rate_service import ExchangeRateService
            fx_warm_task = asyncio.create_task(asyncio.to_thread(ExchangeRateService.get_usd_to_ngn_rate))
        except Exception:
            fx_warm_task = None

    yield

    for task in (worker_task, reminder_task, fx_warm_task):
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    logger.info("Shutting down %s", settings.APP_NAME)


# Initialize FastAPI application
app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Multi-School Drop-Off & Pickup Management with parent-phone QR verification.",
    debug=settings.DEBUG,
    docs_url="/docs" if not settings.is_production else None,
    redoc_url="/redoc" if not settings.is_production else None,
    openapi_url="/openapi.json" if not settings.is_production else None,
    lifespan=lifespan
)

# HTTP GZip compression for regular HTML/JSON payloads while bypassing SSE streams so events flush immediately
class _SSEAwareGZipMiddleware:
    """Apply GZip compression to normal HTTP responses while passing SSE streams unbuffered."""

    def __init__(self, app, minimum_size: int = 500) -> None:
        self.app = app
        self.gzip_app = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http" and scope.get("path", "").endswith("/stream"):
            await self.app(scope, receive, send)
            return
        await self.gzip_app(scope, receive, send)


app.add_middleware(_SSEAwareGZipMiddleware, minimum_size=500)

# CORS middleware for development and API access
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Add standard defense-in-depth security headers and multi-lingual (i18n) context to every HTTP response."""
    path = request.url.path
    # Fast path for static assets: avoid cookie parsing, i18n lookups, and settings checks
    if path.startswith("/static") or path == "/favicon.ico":
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "public, max-age=86400"
        return response

    # Fast path for lightweight machine polling / JSON / service worker endpoints that do not render HTML templates
    is_api_fastpath = (
        path.startswith("/api/")
        or path.startswith("/staff/api/")
        or path == "/sw.js"
        or path in ("/manifest.json", "/manifest.webmanifest")
        or (path.startswith("/parent/qr/") and path.endswith("/status"))
    )

    active_lang = get_request_lang(request) if not is_api_fastpath else "en"
    if not is_api_fastpath:
        lang_meta = get_lang_metadata(active_lang)
        request.state.lang = active_lang
        request.state.text_dir = lang_meta["dir"]
        request.state.lang_meta = lang_meta
        try:
            from app.services.platform_service import PlatformService
            request.state.platform_settings = PlatformService.get_platform_settings()
        except Exception:
            request.state.platform_settings = {}

    response: Response = await call_next(request)
    response.headers["Content-Language"] = active_lang
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://unpkg.com; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
        "font-src 'self' data: https://cdn.jsdelivr.net https://fonts.gstatic.com; "
        "img-src 'self' data: blob: https:; "
        "connect-src 'self' https:; "
        "worker-src 'self'; "
        "manifest-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "object-src 'none'"
    )

    if settings.is_production or settings.SESSION_SECURE_COOKIE:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    # Persist language cookie if ?lang=en|fr|ar was passed in query string
    q_lang = request.query_params.get("lang")
    if q_lang and q_lang.strip().lower()[:2] in SUPPORTED_LANGUAGES and path != "/i18n/set-language":
        response.set_cookie(
            key=LANG_COOKIE_NAME,
            value=active_lang,
            max_age=365 * 86400,
            httponly=False,
            samesite="lax",
            secure=settings.SESSION_SECURE_COOKIE,
            path="/"
        )

    # Browser caching policy: disable caching for dynamic/QR pages
    if path != "/api/health":
        if "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
            response.headers["Pragma"] = "no-cache"

    return response


# Static Assets and Uploads Setup
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
LOGOS_UPLOAD_DIR = os.path.join(STATIC_DIR, "uploads", "logos")
os.makedirs(LOGOS_UPLOAD_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Include Routers
app.include_router(pwa_routes.router)
app.include_router(i18n_routes.router)
app.include_router(auth.router)
app.include_router(parent.router)
app.include_router(staff.router)
app.include_router(admin.router)
app.include_router(platform.router)
app.include_router(account.router)
app.include_router(api_scanner.router)


@app.get("/", tags=["Root"])
async def root(
    request: Request,
    current_user: Optional[User] = Depends(get_current_user_optional)
):
    """Root entry point: redirects authenticated users to their dashboard, otherwise metadata."""
    if current_user:
        return RedirectResponse(url=auth.get_role_redirect_url(current_user.role), status_code=303)

    is_json = request.headers.get("accept", "").startswith("application/json")
    if is_json:
        return {
            "message": f"Welcome to {settings.APP_NAME}",
            "version": settings.APP_VERSION,
            "health_check": "/api/health",
            "login": "/auth/login",
            "docs": "/docs" if settings.DEBUG else None
        }

    return RedirectResponse(url="/auth/login", status_code=303)


@app.get("/login", tags=["Authentication"])
async def root_login():
    """Direct root login URL redirecting to /auth/login."""
    return RedirectResponse(url="/auth/login", status_code=307)


@app.get("/login/{school_code}", tags=["Authentication"])
async def root_school_login(school_code: str):
    """Direct root school code login URL redirecting to /auth/login/{school_code}."""
    return RedirectResponse(url=f"/auth/login/{school_code}", status_code=307)


@app.get("/api/health", tags=["Monitoring"])
async def health_check():
    """System health check endpoint verifying service availability."""
    return JSONResponse(
        status_code=200,
        content={
            "status": "healthy",
            "app": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "environment": settings.ENVIRONMENT,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    )


# PEP 3333 WSGI callable wrapping this FastAPI ASGI application (lazy lifespan startup on first request)
wsgi_app = create_wsgi_app(app)
