from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.constants import SubscriptionStatus
from app.database.models.subscription import Subscription
from app.database.models.user import User, Wallet
from app.database.session import Base
from app.modules.subscriptions.self_service import (
    BYTES_PER_GB,
    add_extra_days,
    add_extra_traffic,
    calculate_custom_plan_price,
    revoke_subscription_uuid,
    transfer_subscription,
    transfer_wallet_balance,
)


def test_calculate_custom_plan_price() -> None:
    p1 = calculate_custom_plan_price(50, 30)
    assert p1["discount_percent"] == 0
    assert p1["final_toman"] == 50 * 2500 + 30 * 1000

    p2 = calculate_custom_plan_price(100, 90)
    assert p2["discount_percent"] == 20
    assert p2["final_toman"] == int(round(p2["base_toman"] * 0.8))

    p3 = calculate_custom_plan_price(250, 120)
    assert p3["discount_percent"] == 25  # capped at 25%


@pytest.mark.asyncio
async def test_self_service_operations() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as db:
        u1 = User(telegram_id=10001, referral_code="REF1")
        u2 = User(telegram_id=10002, referral_code="REF2")
        db.add_all([u1, u2])
        await db.flush()

        w1 = Wallet(user_id=u1.id, balance_irr=5_000_000)  # 500,000 Toman
        db.add(w1)

        sub = Subscription(
            user_id=u1.id,
            server_id=uuid.uuid4(),
            panel_id=uuid.uuid4(),
            inbound_id=uuid.uuid4(),
            client_uuid=str(uuid.uuid4()),
            client_email="test_ss@vpn",
            subscription_token="tok123456",
            traffic_limit_bytes=20 * BYTES_PER_GB,
            expires_at=datetime.now(timezone.utc) + timedelta(days=10),
            status=SubscriptionStatus.ACTIVE,
        )
        db.add(sub)
        await db.commit()

        # 1. Add extra traffic
        res_gb = await add_extra_traffic(db, sub.id, u1.id, 10, price_per_gb=2500)
        assert res_gb["added_gb"] == 10
        assert res_gb["new_traffic_limit_bytes"] == 30 * BYTES_PER_GB
        assert res_gb["new_balance_toman"] == 475_000

        # 2. Add extra days
        res_days = await add_extra_days(db, sub.id, u1.id, 15, price_per_day=1000)
        assert res_days["added_days"] == 15
        assert res_days["new_balance_toman"] == 460_000

        # 3. Revoke UUID
        old_uuid = sub.client_uuid
        res_rev = await revoke_subscription_uuid(db, sub.id, u1.id)
        assert res_rev["old_uuid"] == old_uuid
        assert res_rev["new_uuid"] != old_uuid

        # 4. Transfer wallet balance
        res_wt = await transfer_wallet_balance(db, u1.id, 10002, 60_000)
        assert res_wt["sender_balance_toman"] == 400_000
        assert res_wt["receiver_balance_toman"] == 60_000

        # 5. Transfer subscription
        res_st = await transfer_subscription(db, sub.id, u1.id, 10002)
        assert res_st["to_telegram_id"] == 10002

        # 6. Edge cases
        with pytest.raises(ValueError):
            await transfer_wallet_balance(db, u1.id, 10001, 5000)  # self-transfer
        with pytest.raises(ValueError):
            await transfer_wallet_balance(db, u1.id, 10002, 500)  # below min 1000

    await engine.dispose()
