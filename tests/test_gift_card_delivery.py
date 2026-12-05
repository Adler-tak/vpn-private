import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.database.models  # noqa: F401  (register every table)
from app.database.models.product import Product
from app.database.models.user import User, Wallet
from app.database.session import Base
from app.services.gift_card_service import GiftCardService


def test_buying_a_gift_card_returns_code_and_message():
    async def run():
        engine = create_async_engine("sqlite+aiosqlite://")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            user = User(telegram_id=42, first_name="Ali", referral_code="r42")
            product = Product(name="P <1> & co", price_irr=1_000_000, traffic_bytes=10 * 1024**3, duration_days=30)
            db.add_all([user, product])
            await db.flush()
            db.add(Wallet(user_id=user.id, balance_irr=5_000_000))
            await db.commit()
            result = await GiftCardService.create_gift_card(user, product.id, "Ali", "hi", db)
        await engine.dispose()
        return result

    result = asyncio.run(run())
    assert result["success"], result
    assert result["code"] in result["share_text"]
