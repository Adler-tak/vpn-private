from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.constants import SubscriptionStatus
from app.database.models.panel import Server
from app.database.models.subscription import Subscription
from app.database.session import Base
from app.integrations.panels.multi_panel import (
    SUPPORTED_PANEL_TYPES,
    get_panel_adapter,
)
from app.modules.subscriptions.migration import (
    bulk_migrate_server_subscriptions,
    get_location_traffic_stats,
)


def _mock_httpx_client(status_code: int = 200, json_data: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = b"{}"
    resp.json.return_value = json_data or {}
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.get = AsyncMock(return_value=resp)
    client.post = AsyncMock(return_value=resp)
    client.delete = AsyncMock(return_value=resp)
    return client


@pytest.mark.asyncio
async def test_multi_panel_adapters() -> None:
    assert "marzban" in SUPPORTED_PANEL_TYPES
    assert "hiddify" in SUPPORTED_PANEL_TYPES

    for ptype in ("marzban", "pasarguard", "remnawave", "hiddify", "s-ui"):
        adapter = get_panel_adapter(ptype, "https://panel.example.com", token="tok")
        with patch("httpx.AsyncClient", return_value=_mock_httpx_client(200, {"used_traffic": 100, "data_limit": 1000})):
            assert await adapter.health_check() is True
            created = await adapter.create_client("u@vpn", str(uuid.uuid4()), 10, 30)
            assert created["ok"] is True
            traffic = await adapter.get_client_traffic("u@vpn")
            assert "used_bytes" in traffic and "limit_bytes" in traffic
            assert await adapter.delete_client("u@vpn") is True


@pytest.mark.asyncio
async def test_bulk_migrate_and_location_stats() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as db:
        s1 = Server(name="DE-1", panel_id=uuid.uuid4(), subscription_host="de.example.com", location_name="Germany", location_code="DE", flag_emoji="🇩🇪")
        s2 = Server(name="NL-1", panel_id=uuid.uuid4(), subscription_host="nl.example.com", location_name="Netherlands", location_code="NL", flag_emoji="🇳🇱")
        db.add_all([s1, s2])
        await db.flush()

        sub = Subscription(
            user_id=uuid.uuid4(),
            server_id=s1.id,
            panel_id=uuid.uuid4(),
            inbound_id=uuid.uuid4(),
            client_uuid=str(uuid.uuid4()),
            client_email="mig@vpn",
            subscription_token="migtok1",
            traffic_limit_bytes=10 * (1024 ** 3),
            traffic_used_bytes=2 * (1024 ** 3),
            status=SubscriptionStatus.ACTIVE,
        )
        db.add(sub)
        await db.commit()

        stats_before = await get_location_traffic_stats(db)
        de_before = next(x for x in stats_before if x["location_code"] == "DE")
        assert de_before["active_subscriptions"] == 1
        assert de_before["used_gb"] == 2.0

        mig = await bulk_migrate_server_subscriptions(db, s1.id, s2.id)
        assert mig["migrated_count"] == 1

        stats_after = await get_location_traffic_stats(db)
        nl_after = next(x for x in stats_after if x["location_code"] == "NL")
        assert nl_after["active_subscriptions"] == 1

    await engine.dispose()
