"""Stripe International Multi-Currency Payment Gateway Integration."""
import hashlib
import hmac
import logging
import time
from typing import Any, Dict, Optional, Union
import httpx
from app.integrations.payments.base import (
    BasePaymentGateway,
    PaymentInitResult,
    PaymentVerifyResult,
)
from app.core.config import settings

logger = logging.getLogger(__name__)


class StripeGateway(BasePaymentGateway):
    """Stripe Checkout Sessions REST API v1 integration (Visa / Mastercard / Apple Pay / Google Pay)."""

    SESSION_URL = "https://api.stripe.com/v1/checkout/sessions"
    WEBHOOK_TOLERANCE_SECONDS = 300

    def __init__(
        self,
        secret_key: Optional[str] = None,
        publishable_key: Optional[str] = None,
        currency: Optional[str] = None,
        exchange_rate_toman: Optional[int] = None,
        callback_url: Optional[str] = None,
        webhook_secret: Optional[str] = None,
    ):
        self.secret_key = str(secret_key or getattr(settings, "STRIPE_SECRET_KEY", "")).strip()
        self.publishable_key = str(publishable_key or getattr(settings, "STRIPE_PUBLISHABLE_KEY", "")).strip()
        self.webhook_secret = str(webhook_secret or getattr(settings, "STRIPE_WEBHOOK_SECRET", "")).strip()
        self.currency = str(currency or getattr(settings, "STRIPE_CURRENCY", "USD")).strip().lower()
        try:
            default_rate = getattr(settings, "STRIPE_EXCHANGE_RATE", None) or getattr(settings, "USDT_TOMAN_RATE", 70000)
            self.exchange_rate_toman = max(1, int(exchange_rate_toman or default_rate))
        except Exception:
            self.exchange_rate_toman = 70000
        self.callback_url = callback_url or f"{settings.SERVER_HOST.rstrip('/')}/api/v1/payments/stripe/callback"

    def _get_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.secret_key}",
            "Content-Type": "application/x-www-form-urlencoded",
        }

    async def request_payment(
        self,
        payment_id: str,
        amount_irr: int,
        callback_url: Optional[str] = None,
        description: str = "VPN Private Subscription",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentInitResult:
        """Create a Stripe Checkout Session."""
        cb_url = callback_url or self.callback_url
        meta = metadata or {}
        tracking_code = meta.get("tracking_code") or f"STRP-{payment_id[:8].upper()}"

        if not self.secret_key:
            return PaymentInitResult(
                payment_id=payment_id,
                status="FAILED",
                instructions="کلید Secret Key درگاه استرایپ در پنل مدیریت تنظیم نشده است.",
            )

        amount_toman = max(1000, amount_irr // 10)
        # Convert Toman to target currency smallest unit (cents, minimum 50 cents for Stripe)
        unit_amount_float = amount_toman / float(self.exchange_rate_toman)
        unit_amount_cents = max(50, int(round(unit_amount_float * 100)))

        sep_char = "&" if "?" in cb_url else "?"
        success_url = f"{cb_url}{sep_char}session_id={{CHECKOUT_SESSION_ID}}&tracking_code={tracking_code}"
        cancel_url = f"{cb_url}{sep_char}canceled=1&tracking_code={tracking_code}"

        form_data = {
            "mode": "payment",
            "client_reference_id": tracking_code,
            "success_url": success_url,
            "cancel_url": cancel_url,
            "line_items[0][price_data][currency]": self.currency,
            "line_items[0][price_data][unit_amount]": str(unit_amount_cents),
            "line_items[0][price_data][product_data][name]": description,
            "line_items[0][quantity]": "1",
            "metadata[payment_id]": str(payment_id),
            "metadata[tracking_code]": str(tracking_code),
            "metadata[amount_irr]": str(amount_irr),
        }

        async with httpx.AsyncClient(timeout=20.0) as client:
            try:
                resp = await client.post(self.SESSION_URL, data=form_data, headers=self._get_headers())
                data = resp.json() if resp.text else {}

                if resp.status_code in (200, 201) and data.get("url"):
                    session_id = str(data.get("id", ""))
                    checkout_url = str(data.get("url", ""))
                    return PaymentInitResult(
                        payment_id=payment_id,
                        authority=session_id,
                        redirect_url=checkout_url,
                        tracking_code=tracking_code,
                        status="PENDING",
                        raw_response=data,
                    )
                else:
                    err_obj = data.get("error") or {}
                    err_msg = err_obj.get("message") or f"خطا در اتصال به درگاه استرایپ (HTTP {resp.status_code})"
                    logger.error(f"Stripe session creation error: {err_msg}")
                    return PaymentInitResult(
                        payment_id=payment_id,
                        status="FAILED",
                        instructions=f"خطا در درگاه استرایپ: {err_msg}",
                        raw_response=data,
                    )
            except Exception as e:
                logger.error(f"Stripe request failed exception: {e}")
                return PaymentInitResult(
                    payment_id=payment_id,
                    status="FAILED",
                    instructions=f"عدم امکان برقراری ارتباط با سرور استرایپ: {e}",
                )

    async def verify_payment(
        self,
        authority: str,
        amount_irr: int,
        metadata: Optional[Dict[str, Any]] = None,
        expected_payment_id: Optional[str] = None,
        expected_tracking_code: Optional[str] = None,
    ) -> PaymentVerifyResult:
        """Verify Stripe Checkout Session status server-to-server."""
        if not authority or not self.secret_key:
            return PaymentVerifyResult(
                success=False,
                error_message="شناسه نشست استرایپ یا کلید API نامعتبر است.",
            )

        url = f"{self.SESSION_URL}/{authority}"
        async with httpx.AsyncClient(timeout=20.0) as client:
            try:
                resp = await client.get(url, headers={"Authorization": f"Bearer {self.secret_key}"})
                raw = resp.json() if resp.text else {}
                data = raw if isinstance(raw, dict) else {}

                payment_status = str(data.get("payment_status", "")).lower()
                session_status = str(data.get("status", "")).lower()

                if resp.status_code == 200 and payment_status == "paid":
                    returned_currency = str(data.get("currency") or "").strip().lower()
                    if returned_currency != self.currency.lower():
                        logger.warning(
                            f"Stripe currency mismatch for session {authority}: expected={self.currency}, got={returned_currency}"
                        )
                        return PaymentVerifyResult(
                            success=False,
                            error_message="واحد ارزی تراکنش استرایپ با سفارش مطابقت ندارد.",
                            raw_response=data,
                        )

                    amount_toman = max(1000, amount_irr // 10)
                    expected_cents = max(50, int(round((amount_toman / float(self.exchange_rate_toman)) * 100)))
                    try:
                        amount_total = int(data.get("amount_total") or 0)
                    except (TypeError, ValueError):
                        amount_total = 0

                    if amount_total < expected_cents:
                        logger.warning(
                            f"Stripe amount mismatch for session {authority}: expected>={expected_cents}, got={amount_total}"
                        )
                        return PaymentVerifyResult(
                            success=False,
                            error_message="مبلغ پرداخت‌شده در استرایپ کمتر از مبلغ سفارش است.",
                            raw_response=data,
                        )

                    session_meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
                    exp_pid = expected_payment_id or (metadata.get("payment_id") if isinstance(metadata, dict) else None)
                    exp_tc = expected_tracking_code or (metadata.get("tracking_code") if isinstance(metadata, dict) else None)

                    if exp_pid is not None:
                        returned_pid = str(session_meta.get("payment_id") or "").strip()
                        if returned_pid != str(exp_pid).strip():
                            logger.warning(
                                f"Stripe metadata payment_id mismatch for session {authority}: expected={exp_pid}, got={returned_pid}"
                            )
                            return PaymentVerifyResult(
                                success=False,
                                error_message="شناسه پرداخت استرایپ با سفارش مطابقت ندارد.",
                                raw_response=data,
                            )

                    if exp_tc is not None:
                        returned_tc = str(session_meta.get("tracking_code") or data.get("client_reference_id") or "").strip()
                        if returned_tc != str(exp_tc).strip():
                            logger.warning(
                                f"Stripe metadata tracking_code mismatch for session {authority}: expected={exp_tc}, got={returned_tc}"
                            )
                            return PaymentVerifyResult(
                                success=False,
                                error_message="کد پیگیری استرایپ با سفارش مطابقت ندارد.",
                                raw_response=data,
                            )

                    payment_intent = str(data.get("payment_intent") or authority)
                    return PaymentVerifyResult(
                        success=True,
                        amount_irr=amount_irr,
                        reference_id=payment_intent,
                        raw_response=data,
                    )
                else:
                    err_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
                    err_msg = err_obj.get("message") or f"وضعیت پرداخت در استرایپ تکمیل نشده است ({payment_status or session_status})"
                    return PaymentVerifyResult(
                        success=False,
                        error_message=err_msg,
                        raw_response=data,
                    )
            except Exception as e:
                logger.error(f"Stripe verify exception: {e}")
                return PaymentVerifyResult(
                    success=False,
                    error_message=f"خطا در استعلام تراکنش از استرایپ: {e}",
                )

    def verify_webhook_signature(
        self,
        payload: Union[bytes, str],
        sig_header: str,
        webhook_secret: Optional[str] = None,
        tolerance: int = WEBHOOK_TOLERANCE_SECONDS,
    ) -> bool:
        """Verify Stripe-Signature header using HMAC-SHA256 and timestamp replay tolerance."""
        secret = str(webhook_secret if webhook_secret is not None else self.webhook_secret).strip()
        if not secret or not sig_header:
            return False

        raw_bytes = payload.encode("utf-8") if isinstance(payload, str) else payload
        timestamp_str: Optional[str] = None
        v1_signatures: list[str] = []

        for part in str(sig_header).split(","):
            part = part.strip()
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k == "t":
                timestamp_str = v
            elif k == "v1" and v:
                v1_signatures.append(v)

        if not timestamp_str or not v1_signatures:
            return False

        try:
            ts = int(timestamp_str)
        except (TypeError, ValueError):
            return False

        if tolerance > 0 and abs(int(time.time()) - ts) > tolerance:
            logger.warning(f"Stripe webhook timestamp outside tolerance ({tolerance}s): t={ts}")
            return False

        signed_payload = f"{ts}.".encode("utf-8") + raw_bytes
        expected_sig = hmac.new(
            secret.encode("utf-8"),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()

        return any(hmac.compare_digest(expected_sig, cand) for cand in v1_signatures)

    def validate_session_data(
        self,
        data: Dict[str, Any],
        amount_irr: int,
        expected_payment_id: Optional[str] = None,
        expected_tracking_code: Optional[str] = None,
    ) -> PaymentVerifyResult:
        """Validate a Stripe Checkout Session object against expected currency, amount, and metadata."""
        payment_status = str(data.get("payment_status") or "").lower()
        session_status = str(data.get("status") or "").lower()
        session_id = str(data.get("id") or "")

        if payment_status != "paid":
            return PaymentVerifyResult(
                success=False,
                error_message=f"وضعیت پرداخت در استرایپ تکمیل نشده است ({payment_status or session_status})",
                raw_response=data,
            )

        returned_currency = str(data.get("currency") or "").strip().lower()
        if returned_currency != self.currency.lower():
            logger.warning(
                f"Stripe currency mismatch for session {session_id}: expected={self.currency}, got={returned_currency}"
            )
            return PaymentVerifyResult(
                success=False,
                error_message="واحد ارزی تراکنش استرایپ با سفارش مطابقت ندارد.",
                raw_response=data,
            )

        amount_toman = max(1000, amount_irr // 10)
        expected_cents = max(50, int(round((amount_toman / float(self.exchange_rate_toman)) * 100)))
        try:
            amount_total = int(data.get("amount_total") or 0)
        except (TypeError, ValueError):
            amount_total = 0

        if amount_total < expected_cents:
            logger.warning(
                f"Stripe amount mismatch for session {session_id}: expected>={expected_cents}, got={amount_total}"
            )
            return PaymentVerifyResult(
                success=False,
                error_message="مبلغ پرداخت‌شده در استرایپ کمتر از مبلغ سفارش است.",
                raw_response=data,
            )

        session_meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        if expected_payment_id is not None:
            returned_pid = str(session_meta.get("payment_id") or "").strip()
            if returned_pid != str(expected_payment_id).strip():
                logger.warning(
                    f"Stripe metadata payment_id mismatch for session {session_id}: expected={expected_payment_id}, got={returned_pid}"
                )
                return PaymentVerifyResult(
                    success=False,
                    error_message="شناسه پرداخت استرایپ با سفارش مطابقت ندارد.",
                    raw_response=data,
                )

        if expected_tracking_code is not None:
            returned_tc = str(
                session_meta.get("tracking_code") or data.get("client_reference_id") or ""
            ).strip()
            if returned_tc != str(expected_tracking_code).strip():
                logger.warning(
                    f"Stripe metadata tracking_code mismatch for session {session_id}: expected={expected_tracking_code}, got={returned_tc}"
                )
                return PaymentVerifyResult(
                    success=False,
                    error_message="کد پیگیری استرایپ با سفارش مطابقت ندارد.",
                    raw_response=data,
                )

        payment_intent = str(data.get("payment_intent") or session_id)
        return PaymentVerifyResult(
            success=True,
            amount_irr=amount_irr,
            reference_id=payment_intent,
            raw_response=data,
        )

    def validate_callback(self, params: Dict[str, Any]) -> bool:
        """Validate incoming callback parameters (session_id present and not canceled)."""
        if not params:
            return False
        if params.get("canceled") in (True, "1", "true", 1):
            return False
        session_id = params.get("session_id") or params.get("authority")
        return bool(session_id and str(session_id).strip())
