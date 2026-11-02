"""FastAPI application entry point with security middleware, authentication, and routers."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
from typing import Optional

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle management for startup and graceful shutdown."""
    logger.info("Starting %s v%s in %s mode", settings.APP_NAME, settings.APP_VERSION, settings.ENVIRONMENT)
    
    # Auto-suspend schools with used-up subscription plans on startup
    try:
        from app.database import SessionLocal
        from app.services.subscription_service import SubscriptionService
        with SessionLocal() as db:
            auto_suspended = SubscriptionService.auto_suspend_used_up_schools(db)
            if auto_suspended:
                logger.warning("Startup check: Auto-suspended %d school(s) with used-up subscription plans.", len(auto_suspended))
    except Exception as e:
        logger.error("Startup auto-suspend check failed: %s", e)

    yield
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
