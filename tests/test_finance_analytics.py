import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from app.api.routes.admin import get_financial_analytics


def test_summary_figures_match_chart_windows():
    now = datetime.now(timezone.utc)
    paid = [(1000, now), (2000, now - timedelta(days=10)), (4000, now - timedelta(days=45))]

    class Db:
        async def execute(self, query):
            result = MagicMock()
            result.scalar.return_value = 7000
            columns = [c["name"] for c in query.column_descriptions]
            result.all.return_value = paid if columns == ["amount_irr", "created_at"] else []
            return result

    data = asyncio.run(get_financial_analytics(range_key="month", admin=None, db=Db()))
    assert data["today_revenue_toman"] == 100
    assert data["month_revenue_toman"] == 300 == sum(r["amount_toman"] for r in data["range_sales"])
