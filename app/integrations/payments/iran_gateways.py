"""Integrations for Zibal, AqayePardakht, Vandar, PayPing, and NOWPayments."""
import hashlib
import hmac
import json
from typing import Any, Dict, Optional

import httpx

from app.core.config import settings
from app.integrations.payments.base import (
    BasePaymentGateway,
    PaymentInitResult,
    PaymentVerifyResult,
)


def is_amount_within_limits(amount_toman: int, min_toman: int = 0, max_toman: int = 0) -> bool:
    """Return True if amount_toman satisfies optional min_toman / max_toman bounds."""
    amt = int(amount_toman or 0)
    if min_toman and int(min_toman) > 0 and amt < int(min_toman):
        return False
    if max_toman and int(max_toman) > 0 and amt > int(max_toman):
        return False
    return True


def _default_callback(path: str) -> str:
    host = str(getattr(settings, "SERVER_HOST", "http://localhost:8000") or "http://localhost:8000").rstrip("/")
    api_prefix = str(getattr(settings, "API_V1_STR", "/api/v1") or "/api/v1").rstrip("/")
    return f"{host}{api_prefix}/payments{path}"


class ZibalGateway(BasePaymentGateway):
    """Zibal.ir online payment gateway."""

    def __init__(self, merchant: Optional[str] = None):
        self.merchant = (merchant or "").strip()

    async def request_payment(
        self,
        payment_id: str,
        amount_irr: int,
        callback_url: str,
        description: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentInitResult:
        if not self.merchant:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions="مرچنت زیبال تنظیم نشده است.")
        cb = callback_url or _default_callback("/zibal/callback")
        payload = {
            "merchant": self.merchant,
            "amount": int(amount_irr),
            "callbackUrl": cb,
            "orderId": payment_id,
            "description": description,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post("https://gateway.zibal.ir/v1/request", json=payload)
                data = r.json()
            if data.get("result") == 100 and data.get("trackId"):
                track_id = str(data["trackId"])
                return PaymentInitResult(
                    payment_id=payment_id,
                    authority=track_id,
                    tracking_code=track_id,
                    redirect_url=f"https://gateway.zibal.ir/start/{track_id}",
                    status="PENDING",
                    raw_response=data,
                )
            return PaymentInitResult(
                payment_id=payment_id,
                status="FAILED",
                instructions=f"خطای زیبال: {data.get('message') or data.get('result')}",
                raw_response=data,
            )
        except Exception as exc:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطا در اتصال به زیبال: {exc}")

    async def verify_payment(
        self,
        authority: str,
        amount_irr: int,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentVerifyResult:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    "https://gateway.zibal.ir/v1/verify",
                    json={"merchant": self.merchant, "trackId": authority},
                )
                data = r.json()
            if data.get("result") in (100, 201):
                paid_amt = int(data.get("amount") or amount_irr)
                if paid_amt < int(amount_irr):
                    return PaymentVerifyResult(success=False, error_message="مبلغ پرداختی با مبلغ سفارش مطابقت ندارد.")
                ref = str(data.get("refNumber") or authority)
                return PaymentVerifyResult(
                    success=True,
                    amount_irr=paid_amt,
                    reference_id=ref,
                    card_pan=str(data.get("cardNumber") or ""),
                    raw_response=data,
                )
            return PaymentVerifyResult(success=False, error_message=str(data.get("message") or data.get("result")), raw_response=data)
        except Exception as exc:
            return PaymentVerifyResult(success=False, error_message=str(exc))

    def validate_callback(self, params: Dict[str, Any]) -> bool:
        return str(params.get("success") or "") == "1"


class AqayePardakhtGateway(BasePaymentGateway):
    """AqayePardakht.ir online payment gateway."""

    def __init__(self, pin: Optional[str] = None):
        self.pin = (pin or "").strip()

    async def request_payment(
        self,
        payment_id: str,
        amount_irr: int,
        callback_url: str,
        description: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentInitResult:
        if not self.pin:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions="پین درگاه آقای پرداخت تنظیم نشده است.")
        cb = callback_url or _default_callback("/aqayepardakht/callback")
        payload = {
            "pin": self.pin,
            "amount": int(amount_irr) // 10,
            "callback": cb,
            "invoice_id": payment_id,
            "description": description,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post("https://panel.aqayepardakht.ir/api/v2/create", json=payload)
                data = r.json()
            if data.get("status") == "success" and data.get("transid"):
                transid = str(data["transid"])
                return PaymentInitResult(
                    payment_id=payment_id,
                    authority=transid,
                    tracking_code=transid,
                    redirect_url=f"https://panel.aqayepardakht.ir/startpay/{transid}",
                    status="PENDING",
                    raw_response=data,
                )
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطای آقای پرداخت: {data.get('code')}", raw_response=data)
        except Exception as exc:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطا در اتصال به آقای پرداخت: {exc}")

    async def verify_payment(
        self,
        authority: str,
        amount_irr: int,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentVerifyResult:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    "https://panel.aqayepardakht.ir/api/v2/verify",
                    json={"pin": self.pin, "amount": int(amount_irr) // 10, "transid": authority},
                )
                data = r.json()
            if data.get("status") == "success" and str(data.get("code")) in ("1", "2"):
                return PaymentVerifyResult(success=True, amount_irr=amount_irr, reference_id=str(authority), raw_response=data)
            return PaymentVerifyResult(success=False, error_message=str(data.get("code") or "Verification failed"), raw_response=data)
        except Exception as exc:
            return PaymentVerifyResult(success=False, error_message=str(exc))

    def validate_callback(self, params: Dict[str, Any]) -> bool:
        return str(params.get("status") or "") == "1"


class VandarGateway(BasePaymentGateway):
    """Vandar.io online payment gateway."""

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = (api_key or "").strip()

    async def request_payment(
        self,
        payment_id: str,
        amount_irr: int,
        callback_url: str,
        description: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentInitResult:
        if not self.api_key:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions="کلید API وندار تنظیم نشده است.")
        cb = callback_url or _default_callback("/vandar/callback")
        payload = {
            "api_key": self.api_key,
            "amount": int(amount_irr),
            "callback_url": cb,
            "factorNumber": payment_id,
            "description": description,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post("https://ipg.vandar.io/api/v3/send", json=payload)
                data = r.json()
            if data.get("status") == 1 and data.get("token"):
                token = str(data["token"])
                return PaymentInitResult(
                    payment_id=payment_id,
                    authority=token,
                    tracking_code=token,
                    redirect_url=f"https://ipg.vandar.io/v3/{token}",
                    status="PENDING",
                    raw_response=data,
                )
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطای وندار: {data.get('errors')}", raw_response=data)
        except Exception as exc:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطا در اتصال به وندار: {exc}")

    async def verify_payment(
        self,
        authority: str,
        amount_irr: int,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentVerifyResult:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    "https://ipg.vandar.io/api/v3/verify",
                    json={"api_key": self.api_key, "token": authority},
                )
                data = r.json()
            if data.get("status") == 1:
                paid_amt = int(float(data.get("amount") or amount_irr))
                if paid_amt < int(amount_irr):
                    return PaymentVerifyResult(success=False, error_message="مبلغ پرداختی وندار کمتر از مبلغ سفارش است.")
                ref = str(data.get("transId") or authority)
                return PaymentVerifyResult(success=True, amount_irr=paid_amt, reference_id=ref, raw_response=data)
            return PaymentVerifyResult(success=False, error_message=str(data.get("errors") or "Verification failed"), raw_response=data)
        except Exception as exc:
            return PaymentVerifyResult(success=False, error_message=str(exc))

    def validate_callback(self, params: Dict[str, Any]) -> bool:
        return str(params.get("payment_status") or "").upper() == "OK"


class PayPingGateway(BasePaymentGateway):
    """PayPing.ir online payment gateway."""

    def __init__(self, token: Optional[str] = None):
        self.token = (token or "").strip()

    async def request_payment(
        self,
        payment_id: str,
        amount_irr: int,
        callback_url: str,
        description: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentInitResult:
        if not self.token:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions="توکن پی‌پینگ تنظیم نشده است.")
        cb = callback_url or _default_callback("/payping/callback")
        payload = {
            "amount": int(amount_irr) // 10,
            "returnUrl": cb,
            "clientRefId": payment_id,
            "description": description,
        }
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post("https://api.payping.ir/v2/pay", json=payload, headers=headers)
                data = r.json()
            if r.status_code in (200, 201) and data.get("code"):
                code = str(data["code"])
                return PaymentInitResult(
                    payment_id=payment_id,
                    authority=code,
                    tracking_code=code,
                    redirect_url=f"https://api.payping.ir/v2/pay/gotoipg/{code}",
                    status="PENDING",
                    raw_response=data,
                )
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطای پی‌پینگ: {data}", raw_response=data)
        except Exception as exc:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطا در اتصال به پی‌پینگ: {exc}")

    async def verify_payment(
        self,
        authority: str,
        amount_irr: int,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentVerifyResult:
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    "https://api.payping.ir/v2/pay/verify",
                    json={"refId": authority, "amount": int(amount_irr) // 10},
                    headers=headers,
                )
                data = r.json() if r.content else {}
            if r.status_code == 200:
                return PaymentVerifyResult(
                    success=True,
                    amount_irr=amount_irr,
                    reference_id=str(authority),
                    card_pan=str(data.get("cardNumber") or ""),
                    raw_response=data,
                )
            return PaymentVerifyResult(success=False, error_message=str(data or f"HTTP {r.status_code}"), raw_response=data)
        except Exception as exc:
            return PaymentVerifyResult(success=False, error_message=str(exc))

    def validate_callback(self, params: Dict[str, Any]) -> bool:
        return bool(params.get("refid") or params.get("refId"))


class NOWPaymentsGateway(BasePaymentGateway):
    """NOWPayments.io crypto invoice & HMAC-SHA512 IPN gateway."""

    def __init__(self, api_key: Optional[str] = None, ipn_secret: Optional[str] = None, usd_rate_toman: int = 70000):
        self.api_key = (api_key or "").strip()
        self.ipn_secret = (ipn_secret or "").strip()
        self.usd_rate_toman = max(1000, int(usd_rate_toman or 70000))

    async def request_payment(
        self,
        payment_id: str,
        amount_irr: int,
        callback_url: str,
        description: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentInitResult:
        if not self.api_key:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions="کلید API درگاه NOWPayments تنظیم نشده است.")
        usd_amt = round(max(1.0, (int(amount_irr) // 10) / self.usd_rate_toman), 2)
        ipn_url = callback_url or _default_callback("/nowpayments/ipn")
        payload = {
            "price_amount": usd_amt,
            "price_currency": "usd",
            "order_id": payment_id,
            "order_description": description,
            "ipn_callback_url": ipn_url,
        }
        headers = {"x-api-key": self.api_key, "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post("https://api.nowpayments.io/v1/invoice", json=payload, headers=headers)
                data = r.json()
            if r.status_code in (200, 201) and data.get("invoice_url"):
                inv_id = str(data.get("id") or payment_id)
                return PaymentInitResult(
                    payment_id=payment_id,
                    authority=inv_id,
                    tracking_code=inv_id,
                    redirect_url=str(data["invoice_url"]),
                    status="PENDING",
                    raw_response=data,
                )
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطای NOWPayments: {data.get('message') or data}", raw_response=data)
        except Exception as exc:
            return PaymentInitResult(payment_id=payment_id, status="FAILED", instructions=f"خطا در اتصال به NOWPayments: {exc}")

    async def verify_payment(
        self,
        authority: str,
        amount_irr: int,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PaymentVerifyResult:
        return PaymentVerifyResult(success=True, amount_irr=amount_irr, reference_id=str(authority))

    @staticmethod
    def verify_ipn_signature(payload: Dict[str, Any], signature: str, ipn_secret: str) -> bool:
        """Verify NOWPayments HMAC-SHA512 signature over sorted JSON keys."""
        if not signature or not ipn_secret or not isinstance(payload, dict):
            return False
        sorted_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        expected = hmac.new(ipn_secret.encode("utf-8"), sorted_json.encode("utf-8"), hashlib.sha512).hexdigest()
        return hmac.compare_digest(expected.lower(), signature.strip().lower())

    def validate_callback(self, params: Dict[str, Any]) -> bool:
        return str(params.get("payment_status") or "").lower() in ("finished", "confirmed")
