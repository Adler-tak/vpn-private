"""Read-only figures for the admin panel's stat cards."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.core.constants import PaymentStatus, TicketStatus, UserRole
from app.database.models.audit import AuditLog
from app.database.models.panel import Panel
from app.database.models.payment import Payment
from app.database.models.reseller import LuckyWheelSpin
from app.database.models.subscription import Subscription
from app.database.models.support import SupportMessage, SupportTicket
from app.database.models.user import User, Wallet
from app.services.sales_range import IRAN, bucket_sales

DONE_TICKETS = (TicketStatus.CLOSED, TicketStatus.RESOLVED)


def _utc(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def ticket_timing(tickets, messages, now):
    """tickets: (id, status, created_at); messages: (ticket_id, sender_type, created_at) oldest first."""
    by_ticket = {}
    for ticket_id, sender, at in messages:
        by_ticket.setdefault(ticket_id, []).append((str(sender).upper(), _utc(at)))
    waits, unanswered = [], 0
    for ticket_id, status, created in tickets:
        thread = by_ticket.get(ticket_id, [])
        reply = next((at for sender, at in thread if sender == "ADMIN"), None)
        if reply and _utc(created) >= now - timedelta(days=7):
            waits.append((reply - _utc(created)).total_seconds() / 60)
        if status not in DONE_TICKETS:
            waiting_since = None
            for sender, at in thread:
                waiting_since = None if sender == "ADMIN" else (waiting_since or at)
            if not thread:
                waiting_since = _utc(created)
            if waiting_since and now - waiting_since > timedelta(hours=1):
                unanswered += 1
    return {"avg_first_reply_min": round(sum(waits) / len(waits)) if waits else None, "unanswered_1h": unanswered}


async def collect(db, now=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(IRAN).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    week = now - timedelta(days=7)

    async def one(column, *where):
        return (await db.execute(select(column).where(*where))).scalar() or 0

    async def rows(*columns):
        return (await db.execute(select(*columns))).all()

    paid = await rows(Payment.amount_irr, Payment.created_at, Payment.status)
    approved = [(a, at) for a, at, status in paid if status == PaymentStatus.PAID]
    approved_today = [a for a, at in approved if at and _utc(at) >= today]

    tickets = await rows(SupportTicket.id, SupportTicket.status, SupportTicket.created_at)
    messages = (await db.execute(
        select(SupportMessage.ticket_id, SupportMessage.sender_type, SupportMessage.created_at)
        .order_by(SupportMessage.created_at)
    )).all()
    open_tickets = sum(1 for _, status, _c in tickets if status not in DONE_TICKETS)
    pending = await one(func.count(Payment.id), Payment.status == PaymentStatus.PENDING)

    return {
        "payments": {
            "pending": pending,
            "approved_today": len(approved_today),
            "revenue_today_toman": sum(approved_today) // 10,
            "rejected_today": await one(func.count(Payment.id), Payment.status == PaymentStatus.REJECTED, Payment.updated_at >= today),
        },
        "users": {
            "total": await one(func.count(User.id)),
            "new_week": await one(func.count(User.id), User.created_at >= week),
            "resellers": await one(func.count(User.id), User.role == UserRole.RESELLER),
            "wallet_total_toman": (await one(func.sum(Wallet.balance_irr))) // 10,
        },
        "tickets": {
            "open": open_tickets,
            "closed_week": await one(func.count(SupportTicket.id), SupportTicket.status.in_(DONE_TICKETS), SupportTicket.updated_at >= week),
            **ticket_timing(tickets, messages, now),
        },
        "wheel": {
            "spins_today": await one(func.count(LuckyWheelSpin.id), LuckyWheelSpin.created_at >= today),
            "players_today": await one(func.count(func.distinct(LuckyWheelSpin.user_id)), LuckyWheelSpin.created_at >= today),
            "prizes_week": await one(func.count(LuckyWheelSpin.id), LuckyWheelSpin.created_at >= week, LuckyWheelSpin.prize_type != "empty"),
        },
        "dashboard": {
            "active_services": await one(func.count(Subscription.id), Subscription.status == "ACTIVE"),
            "month_revenue_toman": sum(r["amount_toman"] for r in bucket_sales("month", approved, now)),
            "total_traffic_bytes": await one(func.sum(Subscription.traffic_used_bytes)),
            "servers": [
                {"name": name, "healthy": bool(healthy), "active": bool(active)}
                for name, healthy, active in await rows(Panel.name, Panel.is_healthy, Panel.is_active)
            ],
        },
        "badges": {
            "payments": pending,
            "tickets": open_tickets,
            "audit-logs": await one(func.count(AuditLog.id), AuditLog.created_at >= today),
        },
    }
