"""Live Foreign Exchange (FX) rate service for USD to NGN conversion."""

import logging
import threading
import time
from typing import Dict, Any, Optional
import httpx

from app.config import get_settings

logger = logging.getLogger("school_pickup.exchange_rate")


class ExchangeRateService:
    """
    Fetches, caches, and converts live USD to NGN exchange rates.
    Provides fallback to secondary API and default rate for resilience.
    """

    _cached_rate: Optional[float] = None
    _last_fetched_at: float = 0.0
    _cache_ttl_seconds: int = 900  # 15 minutes cache
    _is_live: bool = False
    _last_source: str = "Default Fallback"
    _lock = threading.Lock()

    @classmethod
    def get_usd_to_ngn_rate(cls, force_refresh: bool = False) -> float:
        """
        Return the current USD to NGN exchange rate.
        Uses thread-safe in-memory cache (with single-flight locking to prevent external API stampedes);
        otherwise fetches live rate from open FX API, falling back cleanly if offline/unreachable.
        """
        settings = get_settings()
        now = time.time()

        if not force_refresh and cls._cached_rate is not None and (now - cls._last_fetched_at) < cls._cache_ttl_seconds:
            return cls._cached_rate

        # Non-blocking fast path: if another worker is already refreshing and we have a cached value, serve it
        acquired = cls._lock.acquire(blocking=force_refresh or cls._cached_rate is None)
        if not acquired:
            return cls._cached_rate if cls._cached_rate is not None else float(getattr(settings, "DEFAULT_USD_NGN_RATE", 1350.00))

        try:
            now = time.time()
            if not force_refresh and cls._cached_rate is not None and (now - cls._last_fetched_at) < cls._cache_ttl_seconds:
                return cls._cached_rate

            # 1. Attempt live fetch from primary open exchange API
            fetched = cls._fetch_live_rate(settings.EXCHANGE_RATE_API_URL)
            if fetched and fetched > 0:
                cls._cached_rate = round(fetched, 2)
                cls._last_fetched_at = now
                cls._is_live = True
                cls._last_source = "Live Market (open.er-api.com)"
                logger.info("Updated live USD/NGN exchange rate: ₦%.2f", cls._cached_rate)
                return cls._cached_rate

            # 2. Attempt secondary open exchange API
            secondary_url = "https://api.exchangerate-api.com/v4/latest/USD"
            fetched_sec = cls._fetch_live_rate(secondary_url)
            if fetched_sec and fetched_sec > 0:
                cls._cached_rate = round(fetched_sec, 2)
                cls._last_fetched_at = now
                cls._is_live = True
                cls._last_source = "Live Market (exchangerate-api.com)"
                logger.info("Updated live USD/NGN rate from secondary source: ₦%.2f", cls._cached_rate)
                return cls._cached_rate

            # 3. If previous cached rate exists, preserve it and extend TTL slightly to avoid hammering offline API
            if cls._cached_rate is not None and cls._cached_rate > 0:
                cls._last_fetched_at = now - max(0, cls._cache_ttl_seconds - 60)
                logger.warning("Using previous cached FX rate ₦%.2f (fetch failed)", cls._cached_rate)
                return cls._cached_rate

            # 4. Fall back to configured default rate
            default_rate = getattr(settings, "DEFAULT_USD_NGN_RATE", 1350.00)
            cls._cached_rate = float(default_rate)
            cls._last_fetched_at = now
            cls._is_live = False
            cls._last_source = "System Default"
            logger.info("Using system default USD/NGN exchange rate: ₦%.2f", cls._cached_rate)
            return cls._cached_rate
        finally:
            cls._lock.release()

    @classmethod
    def _fetch_live_rate(cls, api_url: str) -> Optional[float]:
        """Fetch rate from an external JSON API safely with a short timeout."""
        try:
            with httpx.Client(timeout=1.5) as client:
                resp = client.get(api_url)
                if resp.status_code == 200:
                    data = resp.json()
                    rates = data.get("rates", {})
                    ngn_val = rates.get("NGN")
                    if ngn_val:
                        return float(ngn_val)
        except Exception as e:
            logger.debug("Live exchange rate fetch from %s failed: %s", api_url, e)
        return None

    @classmethod
    def convert_usd_to_ngn(cls, usd_amount: float, rate: Optional[float] = None) -> float:
        """Convert a dollar amount to Naira using the current or supplied rate."""
        effective_rate = rate if rate is not None else cls.get_usd_to_ngn_rate()
        return round(usd_amount * effective_rate, 2)

    @classmethod
    def convert_cents_to_kobo(cls, cents: int, rate: Optional[float] = None) -> int:
        """Convert price in cents (USD minor unit) to kobo (NGN minor unit for Paystack)."""
        effective_rate = rate if rate is not None else cls.get_usd_to_ngn_rate()
        usd = cents / 100.0
        naira = usd * effective_rate
        return int(round(naira * 100))

    @classmethod
    def get_rate_info(cls) -> Dict[str, Any]:
        """Return rich metadata about current rate for display on dashboards."""
        rate = cls.get_usd_to_ngn_rate()
        return {
            "rate": rate,
            "rate_formatted": f"₦{rate:,.2f}",
            "currency_pair": "USD/NGN",
            "is_live": cls._is_live,
            "source": cls._last_source,
            "display": f"$1.00 USD = ₦{rate:,.2f} NGN",
        }
