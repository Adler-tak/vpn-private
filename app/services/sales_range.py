"""Time buckets for the sales chart. Days and hours follow Iran time (UTC+3:30, no DST)."""
from datetime import datetime, timedelta, timezone

IRAN = timezone(timedelta(hours=3, minutes=30))
RANGES = ("today", "yesterday", "week", "month", "all")


def bucket_sales(range_key, payments, now=None):
    """payments: iterable of (amount_irr, created_at in UTC). Returns one row per hour, day or month."""
    local_now = (now or datetime.now(timezone.utc)).astimezone(IRAN)
    today = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    local = [
        (amount or 0, (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(IRAN))
        for amount, at in payments if at
    ]

    if range_key in ("today", "yesterday"):
        start = today if range_key == "today" else today - timedelta(days=1)
        end, fmt = start + timedelta(days=1), "%H:00"
        keys = [f"{hour:02d}:00" for hour in range(24)]
    else:
        end, fmt = today + timedelta(days=1), "%Y-%m-%d"
        if range_key == "all":
            first = min((at for _, at in local), default=today)
            start = min(first.replace(hour=0, minute=0, second=0, microsecond=0), today)
        else:
            start = today - timedelta(days=6 if range_key == "week" else 29)
        days = (end - start).days
        if days > 92:
            fmt = "%Y-%m"
        keys = list(dict.fromkeys((start + timedelta(days=i)).strftime(fmt) for i in range(days)))

    rows = {key: {"date": key, "amount_toman": 0, "orders_count": 0} for key in keys}
    for amount, at in local:
        if start <= at < end:
            row = rows[at.strftime(fmt)]
            row["amount_toman"] += int(amount // 10)
            row["orders_count"] += 1
    return list(rows.values())
