"""Unit and integration tests for self-hosted Bank SMS auto card-to-card verification."""
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.database.models  # noqa: F401
from app.api.routes.payments import router as payments_router
from app.core.constants import PaymentMethod, PaymentStatus, UserRole
from app.database.models.audit import AuditLog
from app.database.models.payment import Payment
from app.database.models.user import User, Wallet
from app.database.session import Base, get_db
from app.integrations.payments.bank_sms import (
    build_bank_sms_reference_id,
    is_sender_allowed,
    normalize_sms_text,
    parse_bank_deposit_sms,
    verify_bank_sms_secret,
)


# =====================================================================
# 1. Parser & Helper Unit Tests
# =====================================================================
def test_normalize_sms_text_persian_and_arabic_digits():
    raw = "واریز: ۱٬۵۰۰٬۰۰۰ ریال\u200c ي ك"
    assert normalize_sms_text(raw) == "واریز: 1,500,000 ریال ی ک"


def test_parse_bank_mellat_and_melli_and_saman():
    r1 = parse_bank_deposit_sms("بانک ملت\nواریز به حساب *1234\nمبلغ 1,250,000 ریال\nمانده 5,000,000", sender="BankMellat")
    assert r1.is_deposit is True
    assert r1.amount_irr == 1_250_000
    assert r1.amount_toman == 125_000
    assert r1.bank_name == "بانک ملت"

    r2 = parse_bank_deposit_sms("بانک ملی\nواریز: 500,000 ریال\nپیگیری: 987654", sender="BMI")
    assert r2.is_deposit is True
    assert r2.amount_irr == 500_000
    assert r2.reference_code == "987654"
    assert r2.bank_name == "بانک ملی"

    r3 = parse_bank_deposit_sms("بانک سامان\nمبلغ 2,000,000 ریال به حساب شما واریز شد.", sender="SamanBank")
    assert r3.is_deposit is True
    assert r3.amount_irr == 2_000_000
    assert r3.bank_name == "بانک سامان"


def test_parse_blubank_toman_and_wepod_and_persian_digits():
    r_blu = parse_bank_deposit_sms("بلو\n۱۰۰,۲۵۰ تومان به حسابت نشست", sender="BluBank")
    assert r_blu.is_deposit is True
    assert r_blu.amount_toman == 100_250
    assert r_blu.amount_irr == 1_002_500
    assert r_blu.unit == "toman"
    assert r_blu.bank_name == "بلوبانک"

    r_wepod = parse_bank_deposit_sms("ویپاد\n+50,000 تومان\nموجودی: 120,000 تومان", sender="WePod")
    assert r_wepod.is_deposit is True
    assert r_wepod.amount_irr == 500_000
    assert r_wepod.bank_name == "ویپاد"


def test_parse_sepah_tejarat_saderat_and_plus_sign():
    r_sepah = parse_bank_deposit_sms("بانک سپه\n+3,500,000 ریال\nمانده: 10,000,000")
    assert r_sepah.is_deposit is True
    assert r_sepah.amount_irr == 3_500_000
    assert r_sepah.bank_name == "بانک سپه"

    r_tej = parse_bank_deposit_sms("بانک تجارت\nواریز: 750,000 ریال\nمانده 1,200,000")
    assert r_tej.is_deposit is True
    assert r_tej.amount_irr == 750_000
    assert r_tej.bank_name == "بانک تجارت"

    r_sad = parse_bank_deposit_sms("بانک صادرات ایران\nبستانکار: 4,100,000 ریال")
    assert r_sad.is_deposit is True
    assert r_sad.amount_irr == 4_100_000
    assert r_sad.bank_name == "بانک صادرات"


def test_reject_withdrawals_otp_and_balance_only():
    w1 = parse_bank_deposit_sms("بانک ملت\nبرداشت از حساب: 500,000 ریال\nمانده 1,000,000")
    assert w1.is_deposit is False
    assert w1.reject_reason == "withdrawal_or_non_deposit"

    w2 = parse_bank_deposit_sms("کسر از حساب بابت خرید از فروشگاه مبلغ 200,000 تومان")
    assert w2.is_deposit is False
    assert w2.reject_reason == "withdrawal_or_non_deposit"

    otp = parse_bank_deposit_sms("رمز پویا: 123456\nمبلغ: 500,000 ریال")
    assert otp.is_deposit is False
    assert otp.reject_reason == "otp_or_security_sms"

    bal = parse_bank_deposit_sms("مانده حساب شما: 5,000,000 ریال")
    assert bal.is_deposit is False
    assert bal.reject_reason == "no_deposit_pattern"

    # Standalone keywords: رمز, پویا, کسر, خرید, انتقال از
    for kw_sms, expected_reason in [
        ("رمز: 445566 مبلغ: 500,000 ریال", "otp_or_security_sms"),
        ("پویا 998877 مبلغ 100,000 تومان", "otp_or_security_sms"),
        ("کسر 250,000 ریال از حساب", "withdrawal_or_non_deposit"),
        ("خرید اینترنتی 300,000 ریال", "withdrawal_or_non_deposit"),
        ("انتقال از کارت 500,000 ریال", "withdrawal_or_non_deposit"),
    ]:
        res = parse_bank_deposit_sms(kw_sms)
        assert res.is_deposit is False
        assert res.reject_reason == expected_reason


@pytest.mark.parametrize(
    "sender,text,expected_bank",
    [
        ("BankMellat", "واریز: 100,000 ریال", "بانک ملت"),
        ("BMI", "واریز: 100,000 ریال", "بانک ملی"),
        ("SamanBank", "واریز: 100,000 ریال", "بانک سامان"),
        ("BluBank", "۱۰۰,۰۰۰ تومان به حسابت نشست", "بلوبانک"),
        ("Pasargad", "واریز: 100,000 ریال", "بانک پاسارگاد"),
        ("Sepah", "واریز: 100,000 ریال", "بانک سپه"),
        ("Saderat", "واریز: 100,000 ریال", "بانک صادرات"),
        ("Tejarat", "واریز: 100,000 ریال", "بانک تجارت"),
        ("BKI", "واریز: 100,000 ریال", "بانک کشاورزی"),
        ("Refah", "واریز: 100,000 ریال", "بانک رفاه"),
        ("Parsian", "واریز: 100,000 ریال", "بانک پارسیان"),
        ("Ayandeh", "واریز: 100,000 ریال", "بانک آینده"),
        ("Shahr", "واریز: 100,000 ریال", "بانک شهر"),
        ("Maskan", "واریز: 100,000 ریال", "بانک مسکن"),
        ("Resalat", "واریز: 100,000 ریال", "بانک رسالت"),
        ("DayBank", "واریز: 100,000 ریال", "بانک دی"),
        ("Sina", "واریز: 100,000 ریال", "بانک سینا"),
        ("ENBank", "واریز: 100,000 ریال", "بانک اقتصاد نوین"),
        ("PostBank", "واریز: 100,000 ریال", "پست بانک"),
        ("WePod", "100,000 تومان به حسابت نشست", "ویپاد"),
        ("Karafarin", "واریز: 100,000 ریال", "بانک کارآفرین"),
        ("Tourism", "واریز: 100,000 ریال", "بانک گردشگری"),
        ("", "پست‌بانک\nواریز: 100,000 ریال", "پست بانک"),
        ("", "بانک اقتصاد نوین\nواریز: 100,000 ریال", "بانک اقتصاد نوین"),
        ("", "بانک دی\nواریز: 100,000 ریال", "بانک دی"),
    ],
)
def test_detect_22_plus_iranian_banks(sender: str, text: str, expected_bank: str):
    res = parse_bank_deposit_sms(text, sender=sender)
    assert res.is_deposit is True
    assert res.bank_name == expected_bank


def test_inline_balance_disambiguation():
    # Single-line SMS with both deposit and مانده/موجودی must pick deposit, never balance
    r1 = parse_bank_deposit_sms("بانک ملت مانده: 9,000,000 ریال واریز: 250,000 ریال")
    assert r1.is_deposit is True
    assert r1.amount_irr == 250_000
    assert r1.amount_toman == 25_000

    r2 = parse_bank_deposit_sms("بانک سامان موجودی حساب: 15,000,000 ریال | +350,000 ریال")
    assert r2.is_deposit is True
    assert r2.amount_irr == 350_000


def test_security_helpers():
    assert verify_bank_sms_secret("my-secret", "my-secret") is True
    assert verify_bank_sms_secret("wrong", "my-secret") is False
    assert verify_bank_sms_secret("", "my-secret") is False

    assert is_sender_allowed("BankMellat", "") is True
    assert is_sender_allowed("BankMellat", "BluBank, BankMellat") is True
    assert is_sender_allowed("+98300017", "BankMellat, +98300017") is True
    assert is_sender_allowed("RandomGuy", "BankMellat, BluBank") is False

    ref1 = build_bank_sms_reference_id("uid-1", "Mellat", 500_000, "text")
    ref2 = build_bank_sms_reference_id("uid-1", "Mellat", 500_000, "text")
    assert ref1 == ref2 and ref1.startswith("BANKSMS:")


# =====================================================================
# 2. Webhook Integration Tests
# =====================================================================
@pytest.fixture
async def webhook_env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    app = FastAPI()
    app.include_router(payments_router, prefix="/api/v1/payments")

    async def override_get_db():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    yield app, session_factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_bank_sms_webhook_auth_test_and_disabled(webhook_env):
    app, _ = webhook_env
    settings_map = {
        "BANK_SMS_SECRET": "top-secret-123",
        "BANK_SMS_ENABLED": "false",
        "BANK_SMS_ALLOWED_SENDERS": "",
        "BANK_SMS_MATCH_WINDOW_MINUTES": "180",
    }

    async def fake_get_val(key, default=""):
        return settings_map.get(key, default)

    with patch("app.services.settings_service.SettingsService.get_value_async", side_effect=fake_get_val):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Bad secret -> 403
            r_bad = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "wrong"},
                json={"text": "واریز 500,000 ریال"},
            )
            assert r_bad.status_code == 403
            assert r_bad.json()["error"] == "bad_secret"

            # 2. Test mode -> 200 with parsed preview
            r_test = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "top-secret-123"},
                json={"test": 1, "sender": "BluBank", "text": "۱۰۰,۲۵۰ تومان به حسابت نشست"},
            )
            assert r_test.status_code == 200
            body = r_test.json()
            assert body["ok"] is True
            assert body["test"] is True
            assert body["parsed"]["is_deposit"] is True
            assert body["parsed"]["amount_irr"] == 1_002_500

            # 3. Disabled -> 403
            r_dis = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "top-secret-123"},
                json={"sender": "BluBank", "text": "۱۰۰,۲۵۰ تومان به حسابت نشست"},
            )
            assert r_dis.status_code == 403
            assert r_dis.json()["error"] == "disabled"


@pytest.mark.asyncio
async def test_bank_sms_webhook_matches_wallet_topup_and_idempotent(webhook_env):
    app, session_factory = webhook_env
    settings_map = {
        "BANK_SMS_SECRET": "top-secret-123",
        "BANK_SMS_ENABLED": "true",
        "BANK_SMS_ALLOWED_SENDERS": "BluBank",
        "BANK_SMS_MATCH_WINDOW_MINUTES": "180",
    }

    async def fake_get_val(key, default=""):
        return settings_map.get(key, default)

    user_id = uuid.uuid4()
    pay_id = uuid.uuid4()
    async with session_factory() as s:
        s.add(User(id=user_id, telegram_id=99887766, first_name="Ali", role=UserRole.CUSTOMER, referral_code="REF_TEST_1"))
        s.add(Wallet(id=uuid.uuid4(), user_id=user_id, balance_irr=0))
        s.add(
            Payment(
                id=pay_id,
                order_id=None,
                user_id=user_id,
                amount_irr=1_002_500,
                provider=PaymentMethod.CARD_TO_CARD,
                status=PaymentStatus.PENDING,
                tracking_code="C2C-TEST1234",
                admin_notes="WALLET_TOPUP",
            )
        )
        await s.commit()

    with (
        patch("app.services.settings_service.SettingsService.get_value_async", side_effect=fake_get_val),
        patch("app.api.routes.payments._handle_payment_success_notification", new_callable=AsyncMock) as mock_notify,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Disallowed sender -> 403
            r_snd = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "top-secret-123"},
                json={"sender": "Other", "text": "۱۰۰,۲۵۰ تومان به حسابت نشست"},
            )
            assert r_snd.status_code == 403

            # Withdrawal -> ignored
            r_wd = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "top-secret-123"},
                json={"sender": "BluBank", "text": "برداشت 100,250 تومان"},
            )
            assert r_wd.status_code == 200
            assert r_wd.json()["ignored"] is True

            # Unmatched deposit -> matched: False + AuditLog
            r_unm = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "top-secret-123"},
                json={"uid": "msg-unm", "sender": "BluBank", "text": "۹۹۹,۰۰۰ تومان به حسابت نشست"},
            )
            assert r_unm.status_code == 200
            assert r_unm.json()["matched"] is False

            # Matched deposit -> approves & credits wallet
            r_ok = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "top-secret-123"},
                json={"uid": "msg-ok-1", "sender": "BluBank", "text": "۱۰۰,۲۵۰ تومان به حسابت نشست"},
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["matched"] is True
            assert r_ok.json()["invoice"] == str(pay_id)
            assert mock_notify.await_count == 1

            # Duplicate retry -> idempotent
            r_dup = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "top-secret-123"},
                json={"uid": "msg-ok-1", "sender": "BluBank", "text": "۱۰۰,۲۵۰ تومان به حسابت نشست"},
            )
            assert r_dup.status_code == 200
            assert r_dup.json()["duplicate"] is True
            assert mock_notify.await_count == 1

            # android_income_sms_gateway_webhook payload format (from, text, sentStamp, receivedStamp, sim)
            r_android = await client.post(
                "/api/v1/payments/bank-sms/webhook",
                headers={"X-Bank-SMS-Secret": "top-secret-123"},
                json={
                    "from": "BluBank",
                    "text": "۸۸۸,۰۰۰ تومان به حسابت نشست",
                    "sentStamp": 1734134400000,
                    "receivedStamp": 1734134405000,
                    "sim": "sim1",
                },
            )
            assert r_android.status_code == 200
            assert r_android.json()["ok"] is True
            assert r_android.json()["matched"] is False

    async with session_factory() as s:
        p = await s.get(Payment, pay_id)
        w = (await s.execute(select(Wallet).where(Wallet.user_id == user_id))).scalar_one()
        audits = (await s.execute(select(AuditLog))).scalars().all()
        assert p.status == PaymentStatus.PAID
        assert w.balance_irr == 1_002_500
        assert any(a.action == "BANK_SMS_AUTO_APPROVED" for a in audits)
        assert any(a.action == "BANK_SMS_UNMATCHED" for a in audits)
