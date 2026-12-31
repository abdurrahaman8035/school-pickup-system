"""Application configuration loaded from environment variables using Pydantic Settings."""

from functools import lru_cache
from typing import List, Union, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Core settings and environment variables for the application."""

    APP_NAME: str = "SafePik"
    APP_TAGLINE: str = "Every Child. Safely Accounted For."
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # Customer Care & WhatsApp Support
    SUPPORT_WHATSAPP: str = "+2348140237801"
    SUPPORT_WHATSAPP_LINK: str = "https://wa.me/2348140237801"

    # Cryptographic secret key for signing cookies and tokens
    SECRET_KEY: str = "dev-insecure-secret-key-change-in-production-min-32-chars-long"

    # Database connection string (PostgreSQL default)
    DATABASE_URL: str = "postgresql://school_admin:p%40NEJb6ZJj%21F@localhost:5432/school_pickup_db"

    # Network and CORS controls
    ALLOWED_HOSTS: Union[List[str], str] = "127.0.0.1,localhost"
    CORS_ORIGINS: Union[List[str], str] = "http://127.0.0.1:8000,http://localhost:8000"

    # Session configuration
    SESSION_COOKIE_NAME: str = "school_pickup_session"
    SESSION_MAX_AGE_SECONDS: int = 86400  # 24 hours
    SESSION_SECURE_COOKIE: bool = False  # Set to True in production with HTTPS

    # QR Pass Configuration
    QR_EXPIRATION_SECONDS: int = 120  # 2 minutes default

    # Timezone (Defaulting to Africa/Lagos for Nigerian market)
    DEFAULT_TIMEZONE: str = "Africa/Lagos"

    # Paystack Payment Gateway & Live FX Rate Configuration
    PAYSTACK_SECRET_KEY: str = "sk_test_e1a49f66ca7927c1dd8ba3cca99969fcbe30083c"
    PAYSTACK_PUBLIC_KEY: str = "pk_test_dc6d3f29724f2e588ec537f1f7bbef302a6ee232"
    PAYSTACK_MOCK_MODE: bool = False
    DEFAULT_USD_NGN_RATE: float = 1350.00
    EXCHANGE_RATE_API_URL: str = "https://open.er-api.com/v6/latest/USD"

    # Outgoing Email / SMTP Server Configuration
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_USE_TLS: bool = True
    SMTP_USE_SSL: bool = False
    EMAIL_SENDER_NAME: str = "SafePik Notifications"
    EMAIL_SENDER_ADDRESS: str = "notifications@safepik.ng"

    @property
    def cors_origins_list(self) -> List[str]:
        """Parse CORS origins into a list of strings."""
        if isinstance(self.CORS_ORIGINS, list):
            return self.CORS_ORIGINS
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def allowed_hosts_list(self) -> List[str]:
        """Parse allowed hosts into a list of strings."""
        if isinstance(self.ALLOWED_HOSTS, list):
            return self.ALLOWED_HOSTS
        return [host.strip() for host in self.ALLOWED_HOSTS.split(",") if host.strip()]

    @property
    def is_production(self) -> bool:
        """Helper to check if running in production mode."""
        return self.ENVIRONMENT.lower() == "production"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore"
    )


@lru_cache()
def get_settings() -> Settings:
    """Return cached application settings singleton."""
    return Settings()


settings = get_settings()
