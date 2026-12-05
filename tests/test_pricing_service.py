import asyncio
import uuid

import pytest

from app.services import pricing_service as pricing


class Product:
    price_irr = 10


@pytest.fixture
def store(monkeypatch):
    data = {}

    async def get_value_async(key, default=None, session=None):
        return data.get(key, default)

    async def set_value(key, value, **_):
        data[key] = str(value)

    monkeypatch.setattr(pricing.SettingsService, "get_value_async", get_value_async)
    monkeypatch.setattr(pricing.SettingsService, "set_value", set_value)
    return data


def test_usd_plan_follows_the_rate(store):
    product, pid = Product(), uuid.uuid4()

    class Db:
        async def get(self, _model, key):
            return product if key == pid else None

        async def commit(self):
            pass

    async def run():
        await pricing.set_usd_price(pid, 2.5)
        assert await pricing.apply_usd_prices(Db()) == 0  # no rate yet: price untouched
        await pricing.save_config("manual", 100_001, None, None)
        assert await pricing.apply_usd_prices(Db()) == 1
        assert product.price_irr == 251_000 * 10
        await pricing.set_usd_price(pid, None)
        assert await pricing.get_usd_prices() == {}

    asyncio.run(run())


def test_rejects_unreasonable_rate(store):
    with pytest.raises(ValueError):
        asyncio.run(pricing.save_config("manual", 5, None, None))
