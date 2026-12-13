"""Notification helpers for broadcasting administrative alerts."""
import html
import logging
import time
import uuid
from typing import List, Optional, Set
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.database.models.audit import AuditLog
from app.database.models.panel import Inbound, Panel, Server
from app.database.models.payment import Payment
from app.database.models.subscription import Subscription
from app.database.models.user import User
from app.core.constants import UserRole
from app.core.config import settings

logger = logging.getLogger(__name__)

RENEWAL_ALERT_COOLDOWN_SEC = 600.0
_renewal_alert_ts: dict[str, float] = {}

RENEWAL_BLOCKED_CUSTOMER_TEXT = (
    "⚠️ <b>در حال حاضر امکان تمدید این سرویس وجود ندارد.</b>\n\n"
    "لوکیشن/سرور سرویس شما موقتاً غیرفعال است. این موضوع همین الان به مدیریت اطلاع داده شد "
    "و در اسرع وقت پیگیری می‌شود. تا زمان رفع مشکل <b>مبلغی از شما کسر نمی‌شود</b>.\n"
    "پس از رفع مشکل، پیام تایید برای شما ارسال خواهد شد."
)

RENEWAL_FAILED_CUSTOMER_TEXT = (
    "⏳ <b>پرداخت شما ثبت شده است، اما تمدید سرویس هنوز انجام نشده.</b>\n\n"
    "به‌دلیل مشکل موقت در سرور/لوکیشن سرویس شما، تمدید خودکار ممکن نشد. "
    "موضوع به مدیریت اطلاع داده شد و پس از رفع مشکل سرویس شما تمدید و به شما اطلاع داده می‌شود. "
    "نیازی به پرداخت مجدد نیست."
)


def _cooldown_ok(key: str) -> bool:
    """Return True (and record) if no alert for this key was sent within the cooldown window."""
    now = time.monotonic()
    last = _renewal_alert_ts.get(key)
    if last is not None and (now - last) < RENEWAL_ALERT_COOLDOWN_SEC:
        return False
    if len(_renewal_alert_ts) > 2000:
        cutoff = now - RENEWAL_ALERT_COOLDOWN_SEC
        for k in [k for k, ts in _renewal_alert_ts.items() if ts < cutoff]:
            _renewal_alert_ts.pop(k, None)
    _renewal_alert_ts[key] = now
    return True


async def get_renewal_blocker(db_session: AsyncSession, sub: Subscription) -> Optional[str]:
    """Return a Persian reason if the subscription cannot currently be renewed, else None."""
    panel = await db_session.get(Panel, sub.panel_id) if sub.panel_id else None
    inbound = await db_session.get(Inbound, sub.inbound_id) if sub.inbound_id else None
    if not panel or not inbound:
        return "سرور مرتبط با سرویس در دسترس نیست."
    if not panel.is_active or not panel.is_healthy:
        return "پنل سرور غیرفعال یا خارج از دسترس است."
    if not inbound.is_active:
        return "اینباند مرتبط با سرویس غیرفعال است."
    return None


async def _describe_subscription(db_session: AsyncSession, sub: Subscription) -> str:
    server = await db_session.get(Server, sub.server_id) if sub.server_id else None
    inbound = await db_session.get(Inbound, sub.inbound_id) if sub.inbound_id else None
    loc = f"{server.flag_emoji or ''} {server.name} ({server.location_code})".strip() if server else "نامشخص"
    ib = (inbound.remark or inbound.tag or f"#{inbound.remote_inbound_id}") if inbound else "نامشخص"
    return f"🌍 لوکیشن: {html.escape(loc)}\n🔌 اینباند: {html.escape(str(ib))}"


async def report_renewal_blocked(
    bot: Bot,
    db_session: AsyncSession,
    user: User,
    sub: Subscription,
    reason: str,
    stage: str,
    payment: Optional[Payment] = None,
    notify_customer: bool = False,
    exclude_admin_id: Optional[int] = None,
) -> bool:
    """Log the blocked renewal and PM all admins (rate-limited). Returns True if an alert was sent."""
    key = f"{stage}:{payment.id if payment else sub.id}:{user.id}"
    if not _cooldown_ok(key):
        return False

    action = "RENEWAL_FAILED" if payment is not None else "RENEWAL_BLOCKED"
    try:
        db_session.add(
            AuditLog(
                actor_id=user.telegram_id,
                actor_role="CUSTOMER",
                action=action,
                target_type="Subscription",
                target_id=str(sub.id),
                details=f"{stage}: {reason} | سرویس {sub.client_email}",
            )
        )
        await db_session.commit()
    except Exception as exc:
        logger.warning(f"Failed to record {action} audit log: {exc}")
        try:
            await db_session.rollback()
        except Exception:
            pass

    where = await _describe_subscription(db_session, sub)
    name = html.escape(user.first_name or "کاربر")
    uname = f"@{html.escape(user.username)}" if user.username else "ندارد"
    pay_line = ""
    if payment is not None:
        pay_line = (
            f"💰 مبلغ پرداخت‌شده: <b>{payment.amount_irr // 10:,} تومان</b>\n"
            f"🔖 شناسه پرداخت: <code>{payment.id}</code>\n"
        )
    title = (
        "🚨 <b>تایید تمدید ناموفق بود (پرداخت ثبت شده، سرویس تمدید نشده)</b>"
        if payment is not None
        else "🚨 <b>مشتری قصد تمدید داشت اما سرویس قابل تمدید نیست</b>"
    )
    text = (
        f"{title}\n\n"
        f"👤 مشتری: {name} ({uname})\n"
        f"🆔 تلگرام: <code>{user.telegram_id}</code>\n"
        f"🏷 سرویس: <code>{html.escape(sub.client_email or '')}</code>\n"
        f"{where}\n"
        f"{pay_line}"
        f"❗️ علت: <b>{html.escape(reason)}</b>\n\n"
        f"👉 اینباند/سرور را فعال کنید یا سرویس را به لوکیشن دیگری منتقل کنید."
    )
    try:
        await notify_all_admins(bot=bot, db_session=db_session, text=text, exclude_telegram_id=exclude_admin_id)
    except Exception as exc:
        logger.error(f"Failed to notify admins about blocked renewal: {exc}")

    if notify_customer and user.telegram_id:
        try:
            await bot.send_message(
                chat_id=user.telegram_id,
                text=RENEWAL_FAILED_CUSTOMER_TEXT,
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.warning(f"Failed to notify customer {user.telegram_id} about failed renewal: {exc}")
    return True


async def report_renewal_approval_failure(
    bot: Bot,
    db_session: AsyncSession,
    payment_id: uuid.UUID,
    error_text: str,
    admin_telegram_id: Optional[int] = None,
) -> bool:
    """Handle a failed admin approval of a RENEWAL payment: log, PM other admins and the customer."""
    payment = await db_session.get(Payment, payment_id)
    if not payment:
        return False
    notes = (payment.admin_notes or "").split("|", 1)[0].strip()
    if not notes.startswith("RENEWAL:"):
        return False
    parts = notes.split(":")
    try:
        sub = await db_session.get(Subscription, uuid.UUID(parts[1].strip()))
    except Exception:
        sub = None
    user = await db_session.get(User, payment.user_id)
    if not sub or not user:
        return False
    blocker = await get_renewal_blocker(db_session, sub)
    reason = blocker or error_text
    return await report_renewal_blocked(
        bot=bot,
        db_session=db_session,
        user=user,
        sub=sub,
        reason=reason,
        stage="approval",
        payment=payment,
        notify_customer=True,
        exclude_admin_id=admin_telegram_id,
    )


async def get_all_admin_telegram_ids(db_session: AsyncSession) -> Set[int]:
    """Retrieve all admin telegram IDs from both static settings and DB roles."""
    admin_ids = set(settings.ADMIN_TELEGRAM_IDS)
    try:
        db_admins = (await db_session.execute(
            select(User).where(User.role.in_([
                UserRole.SUPER_ADMIN,
                UserRole.ADMIN,
                UserRole.FINANCE,
                UserRole.SUPPORT,
            ]))
        )).scalars().all()
        for a in db_admins:
            if a.telegram_id:
                admin_ids.add(a.telegram_id)
    except Exception as e_admins:
        logger.warning(f"Error querying DB admins: {e_admins}")
    return admin_ids


async def notify_all_admins(
    bot: Bot,
    db_session: AsyncSession,
    text: str,
    photo_file_id: Optional[str] = None,
    document_file_id: Optional[str] = None,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    exclude_telegram_id: Optional[int] = None,
):
    """
    Broadcast an administrative alert to all authorized administrators.
    Falls back to text message if photo/doc send fails.
    """
    admin_ids = await get_all_admin_telegram_ids(db_session)
    for admin_tg_id in admin_ids:
        if exclude_telegram_id and admin_tg_id == exclude_telegram_id:
            continue
        try:
            if photo_file_id:
                await bot.send_photo(
                    chat_id=admin_tg_id,
                    photo=photo_file_id,
                    caption=text,
                    reply_markup=reply_markup,
                    parse_mode="HTML",
                )
            elif document_file_id:
                await bot.send_document(
                    chat_id=admin_tg_id,
                    document=document_file_id,
                    caption=text,
                    reply_markup=reply_markup,
                    parse_mode="HTML",
                )
            else:
                await bot.send_message(
                    chat_id=admin_tg_id,
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode="HTML",
                )
        except Exception as exc:
            logger.error(f"Failed to deliver admin notification to {admin_tg_id}: {exc}")
            # Text fallback if media failed
            if photo_file_id or document_file_id:
                try:
                    await bot.send_message(
                        chat_id=admin_tg_id,
                        text=f"⚠️ {text}\n(تصویر یا فایل در دیتابیس ثبت شده است)",
                        reply_markup=reply_markup,
                        parse_mode="HTML",
                    )
                except Exception as fb_exc:
                    logger.error(f"Fallback text notification failed for {admin_tg_id}: {fb_exc}")

