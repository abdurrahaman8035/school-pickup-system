"""FastAPI application entry point with security middleware, authentication, and routers."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import os
from typing import Optional

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.dependencies import get_current_user_optional
from app.models.user import User
from app.routes import auth, parent, staff, admin, platform, api_scanner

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle management for startup, background monitoring, and graceful shutdown."""
    logger.info("Starting %s v%s in %s mode", settings.APP_NAME, settings.APP_VERSION, settings.ENVIRONMENT)
    
    # Ensure all database tables exist
    try:
        from app.database import engine
        from app.models.base import Base
        Base.metadata.create_all(bind=engine)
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
    if settings.ENVIRONMENT.lower() != "testing":
        worker_task = asyncio.create_task(_periodic_auto_suspend_worker())

    yield

    if worker_task:
        worker_task.cancel()
        try:
            await worker_task
        except asyncio.CancelledError:
            pass
    logger.info("Shutting down %s", settings.APP_NAME)


# Initialize FastAPI application
app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Multi-School Drop-Off & Pickup Management with parent-phone QR verification.",
    debug=settings.DEBUG,
    lifespan=lifespan
)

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
    """Add standard defense-in-depth security headers to every HTTP response."""
    response: Response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
    return response


# Static Assets and Uploads Setup
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
LOGOS_UPLOAD_DIR = os.path.join(STATIC_DIR, "uploads", "logos")
os.makedirs(LOGOS_UPLOAD_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Include Routers
app.include_router(auth.router)
app.include_router(parent.router)
app.include_router(staff.router)
app.include_router(admin.router)
app.include_router(platform.router)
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
