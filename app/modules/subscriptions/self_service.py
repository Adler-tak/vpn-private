"""Phase 2: User self-service operations (custom plan, extra traffic/days, revoke UUID, transfers)."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import SubscriptionStatus
from app.database.models.subscription import Subscription
from app.database.models.user import User, Wallet

logger = logging.getLogger(__name__)

BYTES_PER_GB = 1024 ** 3


def calculate_custom_plan_price(
    gb: int,
    days: int,
    price_per_gb: int = 2500,
    price_per_day: int = 1000,
) -> Dict[str, int]:
    """Calculate custom plan price in Toman with tiered discounts (max 25%)."""
    if gb <= 0 or days <= 0:
        raise ValueError("حجم و مدت زمان باید بزرگ‌تر از صفر باشد.")

    base_toman = (gb * price_per_gb) + (days * price_per_day)
    discount_percent = 0
    if gb >= 200:
        discount_percent += 15
    elif gb >= 100:
        discount_percent += 10

    if days >= 90:
        discount_percent += 10

    discount_percent = min(discount_percent, 25)
    final_toman = int(round(base_toman * (100 - discount_percent) / 100))
    return {
        "base_toman": base_toman,
        "discount_percent": discount_percent,
        "final_toman": final_toman,
    }


async def _get_owned_subscription(
    db: AsyncSession,
    subscription_id: Any,
    user_id: Any,
) -> Subscription:
    res = await db.execute(
        select(Subscription).where(
            Subscription.id == subscription_id,
            Subscription.user_id == user_id,
        )
    )
    sub = res.scalar_one_or_none()
    if not sub:
        raise ValueError("اشتراک مورد نظر یافت نشد یا متعلق به شما نیست.")
    return sub


async def _get_or_create_wallet(db: AsyncSession, user_id: Any) -> Wallet:
    res = await db.execute(select(Wallet).where(Wallet.user_id == user_id))
    wallet = res.scalar_one_or_none()
    if not wallet:
        wallet = Wallet(user_id=user_id, balance_irr=0)
        db.add(wallet)
        await db.flush()
    return wallet


async def add_extra_traffic(
    db: AsyncSession,
    subscription_id: Any,
    user_id: Any,
    extra_gb: int,
    price_per_gb: int = 2500,
) -> Dict[str, Any]:
    """Debit user wallet and add extra GB to an active subscription."""
    if extra_gb <= 0:
        raise ValueError("حجم اضافه باید بزرگ‌تر از صفر باشد.")

    sub = await _get_owned_subscription(db, subscription_id, user_id)
    cost_toman = extra_gb * price_per_gb
    cost_irr = cost_toman * 10

    wallet = await _get_or_create_wallet(db, user_id)
    if wallet.balance_irr < cost_irr:
        raise ValueError("موجودی کیف پول برای خرید حجم اضافه کافی نیست.")

    wallet.balance_irr -= cost_irr
    sub.traffic_limit_bytes += extra_gb * BYTES_PER_GB
    if sub.status in (SubscriptionStatus.SUSPENDED, SubscriptionStatus.DISABLED):
        sub.status = SubscriptionStatus.ACTIVE
    await db.commit()
    await db.refresh(sub)

    return {
        "subscription_id": str(sub.id),
        "added_gb": extra_gb,
        "cost_toman": cost_toman,
        "new_traffic_limit_bytes": sub.traffic_limit_bytes,
        "new_balance_toman": wallet.balance_irr // 10,
    }


async def add_extra_days(
    db: AsyncSession,
    subscription_id: Any,
    user_id: Any,
    extra_days: int,
    price_per_day: int = 1000,
) -> Dict[str, Any]:
    """Debit user wallet and extend subscription expiration by extra_days."""
    if extra_days <= 0:
        raise ValueError("تعداد روز اضافه باید بزرگ‌تر از صفر باشد.")

    sub = await _get_owned_subscription(db, subscription_id, user_id)
    cost_toman = extra_days * price_per_day
    cost_irr = cost_toman * 10

    wallet = await _get_or_create_wallet(db, user_id)
    if wallet.balance_irr < cost_irr:
        raise ValueError("موجودی کیف پول برای تمدید زمان کافی نیست.")

    wallet.balance_irr -= cost_irr
    now = datetime.now(timezone.utc)
    exp = sub.expires_at
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    base_time = exp if (exp and exp > now) else now
    sub.expires_at = base_time + timedelta(days=extra_days)
    if sub.status == SubscriptionStatus.EXPIRED:
        sub.status = SubscriptionStatus.ACTIVE
    await db.commit()
    await db.refresh(sub)

    return {
        "subscription_id": str(sub.id),
        "added_days": extra_days,
        "cost_toman": cost_toman,
        "new_expires_at": sub.expires_at.isoformat(),
        "new_balance_toman": wallet.balance_irr // 10,
    }


async def revoke_subscription_uuid(
    db: AsyncSession,
    subscription_id: Any,
    user_id: Any,
) -> Dict[str, str]:
    """Rotate client_uuid and subscription_token for an owned subscription."""
    sub = await _get_owned_subscription(db, subscription_id, user_id)
    old_uuid = sub.client_uuid
    new_uuid = str(uuid.uuid4())
    new_token = uuid.uuid4().hex[:16]

    sub.client_uuid = new_uuid
    sub.subscription_token = new_token
    await db.commit()
    await db.refresh(sub)

    return {
        "subscription_id": str(sub.id),
        "old_uuid": old_uuid,
        "new_uuid": new_uuid,
        "subscription_token": new_token,
    }


async def transfer_subscription(
    db: AsyncSession,
    subscription_id: Any,
    from_user_id: Any,
    to_telegram_id: int,
) -> Dict[str, Any]:
    """Transfer ownership of a subscription to another registered user by telegram_id."""
    sub = await _get_owned_subscription(db, subscription_id, from_user_id)

    res = await db.execute(select(User).where(User.telegram_id == to_telegram_id))
    target_user = res.scalar_one_or_none()
    if not target_user:
        raise ValueError("کاربر مقصد در ربات یافت نشد.")
    if target_user.id == from_user_id:
        raise ValueError("امکان انتقال سرویس به خودتان وجود ندارد.")

    sub.user_id = target_user.id
    await db.commit()
    await db.refresh(sub)

    return {
        "subscription_id": str(sub.id),
        "from_user_id": str(from_user_id),
        "to_user_id": str(target_user.id),
        "to_telegram_id": to_telegram_id,
    }


async def transfer_wallet_balance(
    db: AsyncSession,
    from_user_id: Any,
    to_telegram_id: int,
    amount_toman: int,
) -> Dict[str, Any]:
    """Atomically transfer wallet balance (min 1,000 Toman) to another user."""
    if amount_toman < 1000:
        raise ValueError("حداقل مبلغ انتقال ۱,۰۰۰ تومان است.")

    res = await db.execute(select(User).where(User.telegram_id == to_telegram_id))
    target_user = res.scalar_one_or_none()
    if not target_user:
        raise ValueError("کاربر مقصد در ربات یافت نشد.")
    if target_user.id == from_user_id:
        raise ValueError("امکان انتقال موجودی به خودتان وجود ندارد.")

    sender_wallet = await _get_or_create_wallet(db, from_user_id)
    amount_irr = amount_toman * 10
    if sender_wallet.balance_irr < amount_irr:
        raise ValueError("موجودی کیف پول شما کافی نیست.")

    receiver_wallet = await _get_or_create_wallet(db, target_user.id)
    sender_wallet.balance_irr -= amount_irr
    receiver_wallet.balance_irr += amount_irr
    await db.commit()

    return {
        "from_user_id": str(from_user_id),
        "to_user_id": str(target_user.id),
        "to_telegram_id": to_telegram_id,
        "amount_toman": amount_toman,
        "sender_balance_toman": sender_wallet.balance_irr // 10,
        "receiver_balance_toman": receiver_wallet.balance_irr // 10,
    }
