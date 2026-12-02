"""Security & logic regression tests verifying all critical/major audit fixes."""
import uuid
import hmac
import hashlib
import json
import time
import urllib.parse
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, patch, MagicMock

import pytest
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from app.database.session import Base
import app.database.models  # noqa: F401
from app.core.constants import UserRole, SubscriptionStatus
from app.core.exceptions import InsufficientFundsError
from app.database.models.user import User, Wallet
from app.database.models.panel import Panel, Server, Inbound
from app.database.models.subscription import Subscription
from app.database.models.voucher import Voucher
from app.integrations.payments.perfect_money import PerfectMoneyGateway
from app.integrations.payments.stripe_gw import StripeGateway
from app.integrations.payments.sep import SEPGateway
from app.integrations.payments.zarinpal import ZarinpalGateway
from app.integrations.vpn_ui.wg_config import parse_openvpn_conf, ConfigParseError
from app.integrations.vpn_ui.schemas import WireGuardClientConfig
from app.modules.wallets.service import WalletService
from app.modules.vouchers.service import VoucherService
from app.bot.handlers.admin import is_super_admin


@pytest.fixture
async def mem_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def _sign_tma(user_dict: dict, bot_token: str) -> str:
    params = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohD99999",
        "user": json.dumps(user_dict, separators=(",", ":")),
    }
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    params["hash"] = hmac.new(secret, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(params)


def test_perfect_money_fails_closed_without_passphrase():
    gw = PerfectMoneyGateway(account_id="U1234567", passphrase="")
    assert gw.validate_callback({
        "PAYMENT_ID": "ORD-1",
        "PAYEE_ACCOUNT": "U1234567",
        "PAYMENT_AMOUNT": "10.00",
        "PAYMENT_UNITS": "USD",
        "PAYMENT_BATCH_NUM": "99999",
        "PAYER_ACCOUNT": "U7654321",
        "TIMESTAMPGMT": "1700000000",
        "V2_HASH": "ANYTHING",
    }) is False


def test_perfect_money_rejects_wrong_currency_or_payee():
    gw = PerfectMoneyGateway(account_id="U1234567", passphrase="secret_pass")
    pass_hash = hashlib.md5(b"secret_pass").hexdigest().upper()
    raw = f"ORD-1:U1234567:10.00:EUR:99999:U7654321:{pass_hash}:1700000000"
    v2 = hashlib.md5(raw.encode()).hexdigest().upper()
    assert gw.validate_callback({
        "PAYMENT_ID": "ORD-1",
        "PAYEE_ACCOUNT": "U1234567",
        "PAYMENT_AMOUNT": "10.00",
        "PAYMENT_UNITS": "EUR",
        "PAYMENT_BATCH_NUM": "99999",
        "PAYER_ACCOUNT": "U7654321",
        "TIMESTAMPGMT": "1700000000",
        "V2_HASH": v2,
    }) is False


@pytest.mark.asyncio
async def test_stripe_rejects_underpayment_and_metadata_mismatch():
    gw = StripeGateway(secret_key="sk_test_123", currency="usd", exchange_rate_toman=70000)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "payment_status": "paid",
        "payment_intent": "pi_123",
        "currency": "usd",
        "amount_total": 50,  # $0.50 paid
        "metadata": {"payment_id": "other-payment-id"},
    }
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.get = AsyncMock(return_value=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_client):
        res = await gw.verify_payment(
            authority="cs_test_50c",
            amount_irr=7_000_000,  # 700,000 Toman = $10 = 1000 cents
            expected_payment_id="target-payment-id",
        )
        assert res.success is False


@pytest.mark.asyncio
async def test_zarinpal_handles_empty_list_errors_without_crash():
    gw = ZarinpalGateway(merchant_id="00000000-0000-0000-0000-000000000000", sandbox=True)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"data": [], "errors": {"code": -9, "message": "Validation error"}}
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.post = AsyncMock(return_value=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_client):
        res = await gw.request_payment(
            payment_id="pay-1",
            amount_irr=100_000,
            description="test",
            callback_url="https://example.com/cb",
        )
        assert res.status == "FAILED"
        assert "Validation error" in (res.instructions or "")


@pytest.mark.asyncio
async def test_sep_rejects_amount_mismatch():
    gw = SEPGateway(terminal_id="123456")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"Success": true}'
    mock_resp.json.return_value = {
        "Success": True,
        "ResultCode": 0,
        "TransactionDetail": {"OrginalAmount": 100000, "AffectiveAmount": 100000, "RRN": "998877"},
    }
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.post = AsyncMock(return_value=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_client):
        res = await gw.verify_payment(ref_num="REF123", amount_irr=5_000_000)
        assert res.success is False


@pytest.mark.asyncio
async def test_atomic_wallet_debit_prevents_overdraft(mem_session: AsyncSession):
    user = User(id=uuid.uuid4(), telegram_id=900101, first_name="AtomicUser", referral_code="ref_at1")
    wallet = Wallet(id=uuid.uuid4(), user_id=user.id, balance_irr=100_000)
    mem_session.add_all([user, wallet])
    await mem_session.commit()

    w_svc = WalletService(mem_session)
    await w_svc.debit(user.id, 60_000, order_id="ord-1", reason="PURCHASE")
    await mem_session.commit()

    with pytest.raises(InsufficientFundsError):
        await w_svc.debit(user.id, 60_000, order_id="ord-2", reason="PURCHASE")

    await mem_session.refresh(wallet)
    assert wallet.balance_irr == 40_000


@pytest.mark.asyncio
async def test_voucher_blocks_gift_card_and_password_username_bypass(mem_session: AsyncSession):
    user = User(id=uuid.uuid4(), telegram_id=900102, first_name="Attacker", referral_code="ref_at2")
    gift_v = Voucher(
        id=uuid.uuid4(),
        code="GIFT-ABCD-1234",
        username="Sender | یک هدیه ویژه اینترنت پرسرعت برای تو رفیق! 🎁✨",
        password=None,
        voucher_type="wallet_credit",
        amount_toman=50_000,
        batch_id="telegram_gift",
        is_used=False,
    )
    pass_v = Voucher(
        id=uuid.uuid4(),
        code="VCH-PASS-9999",
        username="secretuser",
        password="secretpassword",
        voucher_type="wallet_credit",
        amount_toman=50_000,
        batch_id="imported_batch",
        is_used=False,
    )
    mem_session.add_all([user, gift_v, pass_v])
    await mem_session.commit()

    v_svc = VoucherService(mem_session)
    res_gift = await v_svc.redeem_voucher("Sender | یک هدیه ویژه اینترنت پرسرعت برای تو رفیق! 🎁✨", user)
    assert res_gift["success"] is False
    assert res_gift["error"] == "NOT_FOUND"

    res_pass = await v_svc.redeem_voucher("secretuser", user)
    assert res_pass["success"] is False
    assert res_pass["error"] == "NOT_FOUND"


def test_bot_super_admin_separation():
    support = User(id=uuid.uuid4(), telegram_id=999001, role=UserRole.SUPPORT, referral_code="ref_s1")
    finance = User(id=uuid.uuid4(), telegram_id=999002, role=UserRole.FINANCE, referral_code="ref_f1")
    admin = User(id=uuid.uuid4(), telegram_id=999003, role=UserRole.ADMIN, referral_code="ref_a1")
    super_admin = User(id=uuid.uuid4(), telegram_id=999004, role=UserRole.SUPER_ADMIN, referral_code="ref_sa1")

    assert is_super_admin(support) is False
    assert is_super_admin(finance) is False
    assert is_super_admin(admin) is False
    assert is_super_admin(super_admin) is True


@pytest.mark.asyncio
async def test_webapp_auto_renew_toggle_no_crash(mem_session: AsyncSession):
    user = User(id=uuid.uuid4(), telegram_id=900105, first_name="AutoUser", referral_code="ref_ar1")
    panel = Panel(id=uuid.uuid4(), name="P", base_url="https://p.local", username="u", _password_encrypted="p")
    server = Server(id=uuid.uuid4(), panel_id=panel.id, name="S", location_code="DE", location_name="DE", subscription_host="sub.local")
    inbound = Inbound(id=uuid.uuid4(), panel_id=panel.id, remote_inbound_id=1, protocol="vless", port=443)
    sub = Subscription(
        id=uuid.uuid4(),
        user_id=user.id,
        server_id=server.id,
        panel_id=panel.id,
        inbound_id=inbound.id,
        client_uuid=str(uuid.uuid4()),
        client_email="ar@test",
        protocol="vless",
        subscription_token="tok_ar1",
        traffic_limit_bytes=10 * 1024**3,
        expires_at=datetime.now(timezone.utc) + timedelta(days=5),
        status=SubscriptionStatus.ACTIVE,
        auto_renew=False,
    )
    mem_session.add_all([user, panel, server, inbound, sub])
    await mem_session.commit()

    from app.api.routes.webapp import webapp_toggle_auto_renew, ToggleAutoRenewRequest
    bot_token = "123456:AUTO-RENEW-TOKEN"
    init_data = _sign_tma({"id": user.telegram_id, "first_name": user.first_name}, bot_token)
    req = ToggleAutoRenewRequest(subscription_id=str(sub.id), enabled=True, telegram_id=user.telegram_id)

    with patch("app.api.routes.webapp._get_active_bot_token", new_callable=AsyncMock, return_value=bot_token):
        res = await webapp_toggle_auto_renew(req=req, authorization=f"tma {init_data}", x_telegram_init_data=None, db=mem_session)
        assert res["success"] is True
        assert res["auto_renew"] is True


def test_openvpn_blocks_prefixed_dangerous_directives_and_wg_blocks_newlines():
    with pytest.raises(ConfigParseError):
        parse_openvpn_conf("client\nremote 1.2.3.4 1194\n--up /bin/sh\n--script-security 2\n--plugin evil.so\n")

    with pytest.raises(ValueError):
        WireGuardClientConfig(
            private_key="A" * 43 + "=",
            address="10.0.0.2/32\nPostUp = id",
            server_public_key="B" * 43 + "=",
            endpoint="1.2.3.4:51820",
        )


def test_web_base_path_routing(monkeypatch):
    from fastapi.testclient import TestClient
    from app.core.config import settings
    from app.api.main import create_app, set_cached_web_base_path

    monkeypatch.setattr(settings, "WEB_BASE_PATH", "secretPanel99")
    set_cached_web_base_path("secretPanel99")
    app_custom = create_app()
    client = TestClient(app_custom)

    assert client.get("/admin").status_code == 404
    assert client.get("/").status_code == 404
    assert client.get("/dashboard").status_code == 404
    assert client.get("/secretPanel99").status_code == 200
    assert client.get("/secretPanel99/").status_code == 200

    # Live switch without recreating the app
    set_cached_web_base_path("livePath42")
    assert client.get("/secretPanel99").status_code == 404
    assert client.get("/livePath42").status_code == 200

    # Reset cache
    set_cached_web_base_path("")
