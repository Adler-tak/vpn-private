from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.database.session import Base
from app.database.models.payment import (
    BankCard,
    get_active_bank_card_or_fallback,
    record_bank_card_usage,
)
from app.integrations.payments.iran_gateways import (
    AqayePardakhtGateway,
    NOWPaymentsGateway,
    PayPingGateway,
    VandarGateway,
    ZibalGateway,
    is_amount_within_limits,
)


def test_is_amount_within_limits() -> None:
    assert is_amount_within_limits(100_000, 0, 0) is True
    assert is_amount_within_limits(100_000, 50_000, 200_000) is True
    assert is_amount_within_limits(50_000, 50_000, 200_000) is True
    assert is_amount_within_limits(200_000, 50_000, 200_000) is True
    assert is_amount_within_limits(49_999, 50_000, 200_000) is False
    assert is_amount_within_limits(200_001, 50_000, 200_000) is False


@pytest.mark.asyncio
async def test_bank_card_daily_limit_rotation_and_reset() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    async with async_session() as db:
        c1 = BankCard(
            card_number="6037991111111111",
            card_holder="Card One",
            bank_name="Melli",
            is_active=True,
            daily_limit_toman=500_000,
            daily_used_toman=450_000,
            daily_reset_date=today_utc,
        )
        c2 = BankCard(
            card_number="6037992222222222",
            card_holder="Card Two",
            bank_name="Mellat",
            is_active=True,
            daily_limit_toman=500_000,
            daily_used_toman=100_000,
            daily_reset_date=today_utc,
        )
        c3 = BankCard(
            card_number="6037993333333333",
            card_holder="Card Three",
            bank_name="Saman",
            is_active=True,
            daily_limit_toman=500_000,
            daily_used_toman=490_000,
            daily_reset_date="2020-01-01",
        )
        db.add_all([c1, c2, c3])
        await db.commit()

        # Request 100k: c3 has stale date so resets to 0 (lowest usage -> picked first)
        picked = await get_active_bank_card_or_fallback(db, amount_toman=100_000)
        assert picked["card_number"] == "6037993333333333"
        assert picked["daily_used_toman"] == 0

        await record_bank_card_usage(db, "6037993333333333", 200_000)
        # Now c2 has 100k, c3 has 200k, c1 has 450k -> c2 is lowest
        picked2 = await get_active_bank_card_or_fallback(db, amount_toman=100_000)
        assert picked2["card_number"] == "6037992222222222"

    await engine.dispose()


def _mock_async_client(response_json: dict, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = response_json
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock(return_value=resp)
    return client


@pytest.mark.asyncio
async def test_zibal_gateway_create_and_verify() -> None:
    gw = ZibalGateway(merchant="zibal")
    with patch("httpx.AsyncClient", return_value=_mock_async_client({"result": 100, "trackId": 98765})):
        res = await gw.request_payment("ord-1", 1_000_000, "https://example.com/cb", "Test Zibal")
        assert res.authority == "98765"
        assert res.redirect_url == "https://gateway.zibal.ir/start/98765"

    with patch("httpx.AsyncClient", return_value=_mock_async_client({"result": 100, "refNumber": "REF123", "amount": 1_000_000})):
        ver = await gw.verify_payment("98765", 1_000_000)
        assert ver.success is True
        assert ver.reference_id == "REF123"


@pytest.mark.asyncio
async def test_aqayepardakht_gateway_create_and_verify() -> None:
    gw = AqayePardakhtGateway(pin="sandbox")
    with patch("httpx.AsyncClient", return_value=_mock_async_client({"status": "success", "transid": "TRX111"})):
        res = await gw.request_payment("ord-2", 500_000, "https://example.com/cb", "Test AqayePardakht")
        assert res.authority == "TRX111"
        assert res.redirect_url == "https://panel.aqayepardakht.ir/startpay/TRX111"

    with patch("httpx.AsyncClient", return_value=_mock_async_client({"status": "success", "code": "1"})):
        ver = await gw.verify_payment("TRX111", 500_000)
        assert ver.success is True


@pytest.mark.asyncio
async def test_vandar_gateway_create_and_verify() -> None:
    gw = VandarGateway(api_key="vandar-key")
    with patch("httpx.AsyncClient", return_value=_mock_async_client({"status": 1, "token": "VTOK1"})):
        res = await gw.request_payment("ord-3", 750_000, "https://example.com/cb", "Test Vandar")
        assert res.authority == "VTOK1"
        assert res.redirect_url == "https://ipg.vandar.io/v3/VTOK1"

    with patch("httpx.AsyncClient", return_value=_mock_async_client({"status": 1, "transId": "VREF9"})):
        ver = await gw.verify_payment("VTOK1", 750_000)
        assert ver.success is True
        assert ver.reference_id == "VREF9"


@pytest.mark.asyncio
async def test_payping_gateway_create_and_verify() -> None:
    gw = PayPingGateway(token="pp-token")
    with patch("httpx.AsyncClient", return_value=_mock_async_client({"code": "PPCODE1"})):
        res = await gw.request_payment("ord-4", 1_200_000, "https://example.com/cb", "Test PayPing")
        assert res.authority == "PPCODE1"
        assert res.redirect_url == "https://api.payping.ir/v2/pay/gotoipg/PPCODE1"

    with patch("httpx.AsyncClient", return_value=_mock_async_client({"amount": 120_000}, status_code=200)):
        ver = await gw.verify_payment("PPREF", 1_200_000)
        assert ver.success is True


def test_nowpayments_ipn_signature_verification() -> None:
    secret = "super-secret-ipn"
    payload = {"payment_status": "finished", "order_id": "42", "price_amount": 10}
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    sig = hmac.new(secret.encode(), canonical.encode(), hashlib.sha512).hexdigest()

    assert NOWPaymentsGateway.verify_ipn_signature(payload, sig, secret) is True
    assert NOWPaymentsGateway.verify_ipn_signature(payload, "bad-sig", secret) is False
