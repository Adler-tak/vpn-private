"""Tests for blocked/failed renewal reporting (inactive inbound/panel -> log + PM admins + PM customer)."""
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.database.models  # noqa: F401
from app.bot import notifications as notif
from app.core.constants import PaymentMethod, PaymentStatus, SubscriptionStatus, UserRole
from app.database.models.audit import AuditLog
from app.database.models.panel import Inbound, Panel, Server
from app.database.models.payment import Payment
from app.database.models.subscription import Subscription
from app.database.models.user import User
from app.database.session import Base


@pytest.fixture
async def env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    notif._renewal_alert_ts.clear()
    async with factory() as s:
        user = User(id=uuid.uuid4(), telegram_id=555111, first_name="Ali", role=UserRole.CUSTOMER, referral_code="REF_RB_1")
        admin = User(id=uuid.uuid4(), telegram_id=777222, first_name="Boss", role=UserRole.ADMIN, referral_code="REF_RB_2")
        panel = Panel(id=uuid.uuid4(), name="P", base_url="https://p.local", username="u", _password_encrypted="p")
        server = Server(id=uuid.uuid4(), panel_id=panel.id, name="DE-1", location_code="DE-1", location_name="DE", subscription_host="sub.local")
        inbound = Inbound(id=uuid.uuid4(), panel_id=panel.id, remote_inbound_id=1, protocol="vless", port=443)
        s.add_all([user, admin, panel, server, inbound])
        await s.flush()
        sub = Subscription(
            id=uuid.uuid4(), user_id=user.id, server_id=server.id, panel_id=panel.id, inbound_id=inbound.id,
            client_uuid=str(uuid.uuid4()), client_email="rb@test", protocol="vless", subscription_token="tok_rb1",
            traffic_limit_bytes=10 * 1024**3, expires_at=datetime.now(timezone.utc) + timedelta(days=5),
            status=SubscriptionStatus.ACTIVE,
        )
        s.add(sub)
        await s.commit()
    yield factory, user.id, sub.id, inbound.id, panel.id
    await engine.dispose()


def _bot():
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.mark.asyncio
async def test_get_renewal_blocker_states(env):
    factory, _, sub_id, inbound_id, panel_id = env
    async with factory() as s:
        sub = await s.get(Subscription, sub_id)
        panel = await s.get(Panel, panel_id)
        inbound = await s.get(Inbound, inbound_id)
        panel.is_active = True
        panel.is_healthy = True
        inbound.is_active = True
        await s.commit()
        assert await notif.get_renewal_blocker(s, sub) is None

        inbound.is_active = False
        await s.commit()
        assert "اینباند" in await notif.get_renewal_blocker(s, sub)

        inbound.is_active = True
        panel.is_healthy = False
        await s.commit()
        assert "پنل" in await notif.get_renewal_blocker(s, sub)


@pytest.mark.asyncio
async def test_report_renewal_blocked_logs_pms_admins_and_is_rate_limited(env):
    factory, user_id, sub_id, _, _ = env
    bot = _bot()
    async with factory() as s:
        user = await s.get(User, user_id)
        sub = await s.get(Subscription, sub_id)
        sent1 = await notif.report_renewal_blocked(bot, s, user, sub, "اینباند مرتبط با سرویس غیرفعال است.", stage="renew_start")
        sent2 = await notif.report_renewal_blocked(bot, s, user, sub, "اینباند مرتبط با سرویس غیرفعال است.", stage="renew_start")
        assert sent1 is True and sent2 is False

        logs = (await s.execute(select(AuditLog).where(AuditLog.action == "RENEWAL_BLOCKED"))).scalars().all()
        assert len(logs) == 1
        assert bot.send_message.await_count >= 1
        texts = " ".join(str(c.kwargs.get("text", "")) for c in bot.send_message.await_args_list)
        assert "rb@test" in texts and "اینباند" in texts


@pytest.mark.asyncio
async def test_report_renewal_approval_failure_pms_customer_and_admins(env):
    factory, user_id, sub_id, inbound_id, _ = env
    bot = _bot()
    async with factory() as s:
        inbound = await s.get(Inbound, inbound_id)
        inbound.is_active = False
        pay = Payment(
            id=uuid.uuid4(), order_id=None, user_id=user_id, amount_irr=3_490_140,
            provider=PaymentMethod.CARD_TO_CARD, status=PaymentStatus.PENDING, tracking_code="REN-TEST01",
            admin_notes=f"RENEWAL:{sub_id}:{uuid.uuid4()}",
        )
        s.add(pay)
        await s.commit()

        ok = await notif.report_renewal_approval_failure(bot, s, pay.id, "boom", admin_telegram_id=777222)
        assert ok is True

        logs = (await s.execute(select(AuditLog).where(AuditLog.action == "RENEWAL_FAILED"))).scalars().all()
        assert len(logs) == 1
        recipients = [c.kwargs.get("chat_id") for c in bot.send_message.await_args_list]
        assert 555111 in recipients  # customer informed
        assert 777222 not in recipients  # approving admin excluded (already saw the alert)

        # non-renewal payments are ignored
        other = Payment(
            id=uuid.uuid4(), order_id=None, user_id=user_id, amount_irr=100_000,
            provider=PaymentMethod.CARD_TO_CARD, status=PaymentStatus.PENDING, tracking_code="C2C-OTHER1",
            admin_notes="WALLET_TOPUP",
        )
        s.add(other)
        await s.commit()
        assert await notif.report_renewal_approval_failure(bot, s, other.id, "x") is False
