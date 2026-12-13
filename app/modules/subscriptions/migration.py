"""Phase 3: Bulk server subscription migration and location traffic analytics."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import SubscriptionStatus
from app.database.models.panel import Server
from app.database.models.subscription import Subscription


async def bulk_migrate_server_subscriptions(
    db: AsyncSession,
    source_server_id: Any,
    target_server_id: Any,
    target_panel_id: Optional[Any] = None,
    target_inbound_id: Optional[Any] = None,
) -> Dict[str, Any]:
    """Move all ACTIVE subscriptions from source_server_id to target_server_id."""
    if str(source_server_id) == str(target_server_id):
        raise ValueError("سرور مبدا و مقصد نمی‌توانند یکسان باشند.")

    res = await db.execute(
        select(Subscription).where(
            Subscription.server_id == source_server_id,
            Subscription.status == SubscriptionStatus.ACTIVE,
        )
    )
    subs = res.scalars().all()
    for sub in subs:
        sub.server_id = target_server_id
        if target_panel_id is not None:
            sub.panel_id = target_panel_id
        if target_inbound_id is not None:
            sub.inbound_id = target_inbound_id

    await db.commit()
    return {
        "migrated_count": len(subs),
        "source_server_id": str(source_server_id),
        "target_server_id": str(target_server_id),
    }


async def get_location_traffic_stats(db: AsyncSession) -> List[Dict[str, Any]]:
    """Aggregate active subscription count and traffic usage/limit per Server."""
    stmt = (
        select(
            Server.id,
            Server.name,
            Server.location_name,
            Server.location_code,
            func.count(Subscription.id).label("active_count"),
            func.coalesce(func.sum(Subscription.traffic_used_bytes), 0).label("used_bytes"),
            func.coalesce(func.sum(Subscription.traffic_limit_bytes), 0).label("limit_bytes"),
        )
        .outerjoin(
            Subscription,
            (Subscription.server_id == Server.id) & (Subscription.status == SubscriptionStatus.ACTIVE),
        )
        .group_by(Server.id, Server.name, Server.location_name, Server.location_code)
    )
    rows = (await db.execute(stmt)).all()
    return [
        {
            "server_id": str(r.id),
            "server_name": r.name,
            "location_name": r.location_name,
            "location_code": r.location_code,
            "active_subscriptions": int(r.active_count or 0),
            "used_gb": round(int(r.used_bytes or 0) / (1024 ** 3), 2),
            "limit_gb": round(int(r.limit_bytes or 0) / (1024 ** 3), 2),
        }
        for r in rows
    ]
