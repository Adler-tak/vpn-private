from datetime import datetime, timezone

from app.services.sales_range import bucket_sales

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
PAYMENTS = [
    (1000, datetime(2026, 12, 4, 21, 0)),  # 00:30 on the 5th in Iran
    (2000, datetime(2026, 12, 4, 10, 0)),
    (3000, datetime(2026, 11, 20, 10, 0)),
    (4000, datetime(2026, 1, 1, 10, 0)),
]


def total(key):
    return sum(r["amount_toman"] for r in bucket_sales(key, PAYMENTS, NOW))


def test_ranges():
    assert [total(k) for k in ("today", "yesterday", "week", "month", "all")] == [100, 200, 300, 600, 1000]
    assert len(bucket_sales("today", [], NOW)) == 24
    assert len(bucket_sales("week", [], NOW)) == 7
    assert len(bucket_sales("all", [], NOW)) == 1
    assert bucket_sales("all", PAYMENTS, NOW)[0]["date"] == "2026-01"
