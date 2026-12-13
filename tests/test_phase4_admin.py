from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.constants import PaymentMethod, PaymentStatus
from app.database.models.payment import Payment
from app.database.session import Base
from app.modules.resellers.service import (
    bulk_review_payments,
    get_reseller_tenant,
    upsert_reseller_tenant,
)
from app.services.backup_service import create_sqlite_backup


@pytest.mark.asyncio
async def test_reseller_tenant_and_bulk_review() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as db:
        uid = str(uuid.uuid4())
        cfg = await upsert_reseller_tenant(
            db,
            user_id=uid,
            brand_name="AlphaVPN",
            discount_percent=20,
            monthly_quota_toman=5_000_000,
            bot_username="@AlphaVPNBot",
        )
        assert cfg["brand_name"] == "AlphaVPN"
        assert cfg["bot_username"] == "AlphaVPNBot"

        fetched = await get_reseller_tenant(db, uid)
        assert fetched is not None
        assert fetched["discount_percent"] == 20

        p1 = Payment(
            user_id=uuid.uuid4(),
            amount_irr=1_000_000,
            status=PaymentStatus.PENDING,
            tracking_code="TRK-1",
        )
        p2 = Payment(
            user_id=uuid.uuid4(),
            amount_irr=2_000_000,
            status=PaymentStatus.PENDING,
            tracking_code="TRK-2",
        )
        db.add_all([p1, p2])
        await db.commit()

        res = await bulk_review_payments(db, [str(p1.id), str(p2.id)], "approve")
        assert res["updated_count"] == 2
        assert res["action"] == "approve"

    await engine.dispose()


def test_create_sqlite_backup_and_rotation(tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO t (id) VALUES (1)")
    conn.commit()
    conn.close()

    backup_dir = tmp_path / "backups"
    for _ in range(4):
        res = create_sqlite_backup(db_file, backup_dir, keep_last=2)

    assert res["total_backups"] == 2
    assert Path(res["backup_file"]).exists()
