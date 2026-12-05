import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.database.models  # noqa: F401
from app.database.session import Base
from app.services import insights_service, maintenance

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def test_collect_runs_on_an_empty_database():
    async def run():
        engine = create_async_engine("sqlite+aiosqlite://")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine)() as db:
            data = await insights_service.collect(db, NOW)
        await engine.dispose()
        return data

    data = asyncio.run(run())
    assert data["payments"]["pending"] == 0
    assert data["tickets"]["avg_first_reply_min"] is None


def test_ticket_timing():
    created = NOW - timedelta(hours=3)
    tickets = [(1, "OPEN", created), (2, "OPEN", created), (3, "CLOSED", created)]
    messages = [(1, "CUSTOMER", created), (1, "ADMIN", created + timedelta(minutes=10)), (2, "CUSTOMER", created)]
    assert insights_service.ticket_timing(tickets, messages, NOW) == {"avg_first_reply_min": 10, "unanswered_1h": 1}


def test_maintenance_blocks_only_purchases():
    assert maintenance.blocks(callback_data="buy_prod:1")
    assert maintenance.blocks(callback_data="rnw:abc")
    assert maintenance.blocks(text="🛒 خرید سرویس")
    assert not maintenance.blocks(callback_data="sub_qr:1")
    assert not maintenance.blocks(text="🔄 تمدید سرویس")  # this button also opens "my services"
