"""Paystack Payment Gateway Integration Service."""

import logging
import uuid
from typing import Dict, Any, Optional
import httpx

from app.config import get_settings

logger = logging.getLogger("school_pickup.paystack")


class PaystackService:
    """Handles payment initialization and verification with Paystack."""

    PAYSTACK_INITIALIZE_URL = "https://api.paystack.co/transaction/initialize"
    PAYSTACK_VERIFY_URL = "https://api.paystack.co/transaction/verify/{}"

    @classmethod
    def is_mock_mode(cls) -> bool:
        """Check if running in mock/sandbox simulation mode."""
        settings = get_settings()
        sec_key = settings.PAYSTACK_SECRET_KEY or ""
        # If explicitly in test environment, default to mock
        if settings.ENVIRONMENT.lower() == "testing":
            return True
        if getattr(settings, "PAYSTACK_MOCK_MODE", True):
            if sec_key and not sec_key.startswith("sk_test_mock") and (sec_key.startswith("sk_live_") or sec_key.startswith("sk_test_")):
                return False
            return True
        return False

    @classmethod
    def initialize_transaction(
        cls,
        email: str,
        amount_kobo: int,
        callback_url: str,
        reference: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Initialize a Paystack checkout transaction.
        Returns dictionary containing 'authorization_url', 'reference', and 'access_code'.
        """
        settings = get_settings()
        ref = reference or f"PSK_{uuid.uuid4().hex[:12].upper()}"

        # If in Mock mode or test environment, provide interactive simulated checkout URL
        if cls.is_mock_mode():
            logger.info("Initializing simulated Paystack transaction for %s (ref: %s, amount_kobo: %d)", email, ref, amount_kobo)
            mock_checkout_url = f"/admin/subscription/paystack/mock-checkout?reference={ref}&amount={amount_kobo}"
            return {
                "status": True,
                "message": "Authorization URL created (Mock Mode)",
                "data": {
                    "authorization_url": mock_checkout_url,
                    "access_code": f"mock_acc_{ref}",
                    "reference": ref,
                }
            }

        # Live Paystack API call
        headers = {
            "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "email": email,
            "amount": amount_kobo,
            "callback_url": callback_url,
            "reference": ref,
            "metadata": metadata or {},
        }

        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(cls.PAYSTACK_INITIALIZE_URL, json=payload, headers=headers)
                data = resp.json()
                if resp.status_code in [200, 201] and data.get("status"):
                    return data
                logger.error("Paystack API error during initialize: %s", data.get("message"))
                raise ValueError(data.get("message", "Paystack transaction initialization failed"))
        except httpx.RequestError as e:
            logger.error("Paystack network error: %s", e)
            raise ValueError(f"Unable to reach Paystack payment gateway: {e}")

    @classmethod
    def verify_transaction(cls, reference: str) -> Dict[str, Any]:
        """
        Verify a transaction with Paystack by its unique reference.
        Returns dictionary containing transaction status and details.
        """
        settings = get_settings()

        # Mock Mode Verification
        if reference.startswith("PSK_MOCK_") or (reference.startswith("PSK_") and cls.is_mock_mode()):
            logger.info("Verifying mock Paystack reference: %s", reference)
            return {
                "status": True,
                "message": "Verification successful (Mock Mode)",
                "data": {
                    "status": "success",
                    "reference": reference,
                    "amount": 2000000,
                    "gateway_response": "Successful (Mock)",
                    "channel": "card",
                    "currency": "NGN",
                    "paid_at": None,
                }
            }

        # Live Paystack Verification
        headers = {
            "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
        }
        verify_url = cls.PAYSTACK_VERIFY_URL.format(reference)

        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(verify_url, headers=headers)
                data = resp.json()
                if resp.status_code == 200 and data.get("status"):
                    return data
                logger.error("Paystack verification error: %s", data.get("message"))
                return {
                    "status": False,
                    "message": data.get("message", "Transaction verification failed"),
                    "data": {"status": "failed"}
                }
        except httpx.RequestError as e:
            logger.error("Paystack network error during verify: %s", e)
            return {
                "status": False,
                "message": f"Network error verifying payment: {e}",
                "data": {"status": "failed"}
            }
