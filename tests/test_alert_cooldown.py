from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.constants import SubscriptionStatus
from app.database.models.subscription import Subscription
from app.database.models.user import User
from app.database.session import Base
from app.services.smart_alert_service import SmartAlertService


@pytest.mark.asyncio
async def test_smart_alert_24h_cooldown() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as db:
        u = User(telegram_id=99001, referral_code="ALERT1")
        db.add(u)
        await db.flush()

        sub = Subscription(
            user_id=u.id,
            server_id=uuid.uuid4(),
            panel_id=uuid.uuid4(),
            inbound_id=uuid.uuid4(),
            client_uuid=str(uuid.uuid4()),
            client_email="alert@vpn",
            subscription_token="alerttok1",
            traffic_limit_bytes=10 * (1024 ** 3),
            traffic_used_bytes=9 * (1024 ** 3),  # 90% >= 80%
            expires_at=datetime.now(timezone.utc) + timedelta(days=2),
            status=SubscriptionStatus.ACTIVE,
        )
        db.add(sub)
        await db.commit()

        bot = MagicMock()
        bot.send_message = AsyncMock()

        # 1. First run: sends 1 alert and sets last_alert_at
        res1 = await SmartAlertService.process_smart_alerts(db, bot_instance=bot)
        assert res1["traffic_alerts_sent"] == 1
        assert res1["time_alerts_sent"] == 0
        assert bot.send_message.call_count == 1
        await db.refresh(sub)
        assert sub.last_alert_at is not None

        # 2. Second run immediately (within 24h): sends 0 alerts
        res2 = await SmartAlertService.process_smart_alerts(db, bot_instance=bot)
        assert res2["traffic_alerts_sent"] == 0
        assert res2["time_alerts_sent"] == 0
        assert bot.send_message.call_count == 1

        # 3. Simulate 25 hours elapsed: sends 1 alert again
        sub.last_alert_at = datetime.now(timezone.utc) - timedelta(hours=25)
        await db.commit()
        res3 = await SmartAlertService.process_smart_alerts(db, bot_instance=bot)
        assert res3["traffic_alerts_sent"] == 1
        assert bot.send_message.call_count == 2

    await engine.dispose()
