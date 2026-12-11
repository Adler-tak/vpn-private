"""Rikhtam (rikhtam.com) auto card-to-card verification integration."""
import hmac
import random
from typing import Any, Dict

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import PaymentStatus
from app.database.models.payment import Payment


def verify_rikhtam_key(provided_key: str, expected_secret: str) -> bool:
    """Constant-time comparison for Rikhtam gateway secret key."""
    if not provided_key or not expected_secret:
        return False
    return hmac.compare_digest(provided_key.strip(), expected_secret.strip())


async def register_rikhtam_hook(secret: str, webhook_url: str) -> Dict[str, Any]:
    """Register the webhook callback URL on Rikhtam using the gateway secret key."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            "https://rikhtam.com/api.php",
            data={"a": "hook", "key": secret.strip(), "url": webhook_url.strip()},
        )
        try:
            data = resp.json()
        except Exception:
            data = {"ok": False, "error": f"HTTP {resp.status_code}"}
        return data


async def pick_unique_amount_irr(db: AsyncSession, base_amount_irr: int) -> int:
    """Pick a unique Toman-aligned IRR amount not currently used by any PENDING payment."""
    if base_amount_irr < 100_000:
        return base_amount_irr

    res = await db.execute(
        select(Payment.amount_irr).where(Payment.status == PaymentStatus.PENDING)
    )
    active_amounts = set(res.scalars().all())

    candidates = list(range(1, 100))
    random.shuffle(candidates)
    for offset in candidates:
        candidate = base_amount_irr + (offset * 10)
        if candidate not in active_amounts:
            return candidate
    return base_amount_irr + (random.randint(100, 999) * 10)
