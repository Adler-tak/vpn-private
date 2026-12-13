"""Phase 4: Reseller multi-tenant configuration and bulk payment review."""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import PaymentStatus
from app.database.models.payment import Payment
from app.database.models.setting import SystemSetting


async def upsert_reseller_tenant(
    db: AsyncSession,
    user_id: Any,
    brand_name: str,
    discount_percent: int = 0,
    monthly_quota_toman: int = 0,
    bot_username: str = "",
) -> Dict[str, Any]:
    """Create or update a reseller's multi-tenant configuration in SystemSetting."""
    if not (0 <= discount_percent <= 80):
        raise ValueError("درصد تخفیف نماینده باید بین ۰ تا ۸۰ باشد.")
    if monthly_quota_toman < 0:
        raise ValueError("سهمیه ماهانه نمی‌تواند منفی باشد.")

    key = f"reseller_tenant:{user_id}"
    payload = {
        "user_id": str(user_id),
        "brand_name": brand_name.strip(),
        "discount_percent": int(discount_percent),
        "monthly_quota_toman": int(monthly_quota_toman),
        "bot_username": bot_username.strip().lstrip("@"),
    }
    raw = json.dumps(payload, ensure_ascii=False)

    existing = (await db.execute(select(SystemSetting).where(SystemSetting.key == key))).scalar_one_or_none()
    if existing:
        existing.value = raw
        existing.category = "reseller"
    else:
        db.add(SystemSetting(key=key, value=raw, category="reseller"))
    await db.commit()
    return payload


async def get_reseller_tenant(db: AsyncSession, user_id: Any) -> Optional[Dict[str, Any]]:
    """Fetch a reseller's multi-tenant configuration if present."""
    key = f"reseller_tenant:{user_id}"
    setting = (await db.execute(select(SystemSetting).where(SystemSetting.key == key))).scalar_one_or_none()
    if not setting or not setting.value:
        return None
    return json.loads(setting.value)


async def bulk_review_payments(
    db: AsyncSession,
    payment_ids: List[str],
    action: str,
) -> Dict[str, Any]:
    """Approve or reject multiple pending payments in one batch."""
    act = (action or "").strip().lower()
    if act not in ("approve", "reject"):
        raise ValueError("عملیات باید approve یا reject باشد.")

    target_status = PaymentStatus.PAID if act == "approve" else PaymentStatus.REJECTED
    parsed_ids = [uuid.UUID(str(pid)) for pid in payment_ids]
    if not parsed_ids:
        return {"updated_count": 0, "action": act}

    res = await db.execute(
        select(Payment).where(
            Payment.id.in_(parsed_ids),
            Payment.status == PaymentStatus.PENDING,
        )
    )
    payments = res.scalars().all()
    for p in payments:
        p.status = target_status
    await db.commit()
    return {"updated_count": len(payments), "action": act}
