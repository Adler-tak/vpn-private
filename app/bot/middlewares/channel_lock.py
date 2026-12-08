"""Mandatory Telegram Channel Join Middleware."""
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Tuple
from aiogram import BaseMiddleware, Bot
from aiogram.types import TelegramObject, Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from app.core.config import settings

logger = logging.getLogger(__name__)
_MEMBER_CACHE: Dict[Tuple[str, int], float] = {}
_MEMBER_CACHE_TTL = 180.0


class MandatoryChannelJoinMiddleware(BaseMiddleware):
    """
    Blocks non-admin users from interacting with the bot if MANDATORY_CHANNEL_ENABLED is True
    and the user has not joined settings.CHANNEL_USERNAME.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        # If mandatory channel join is disabled, bypass check
        if not getattr(settings, "MANDATORY_CHANNEL_ENABLED", False):
            return await handler(event, data)

        channel = getattr(settings, "CHANNEL_USERNAME", "").strip().lstrip("@")
        if not channel:
            return await handler(event, data)

        event_user = data.get("event_from_user")
        if not event_user:
            return await handler(event, data)

        # Admins are globally exempt from mandatory channel membership
        admin_ids = [int(a) for a in getattr(settings, "ADMIN_TELEGRAM_IDS", []) if str(a).isdigit()]
        if event_user.id in admin_ids:
            return await handler(event, data)

        # Allow check_channel_membership callback query to reach its dedicated handler
        if isinstance(event, CallbackQuery) and event.data == "check_channel_membership":
            return await handler(event, data)

        bot: Bot = data.get("bot")
        if not bot:
            return await handler(event, data)

        # Check membership (with 3-minute positive cache to keep inline buttons snappy)
        cache_key = (channel.lower(), event_user.id)
        now = time.monotonic()
        cached_exp = _MEMBER_CACHE.get(cache_key)
        if cached_exp is not None and now < cached_exp:
            return await handler(event, data)

        is_member = await self._is_channel_member(bot, f"@{channel}", event_user.id)
        if is_member:
            _MEMBER_CACHE[cache_key] = now + _MEMBER_CACHE_TTL
            return await handler(event, data)

        # Not a member -> show join channel prompt
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📢 عضویت در کانال رسمی", url=f"https://t.me/{channel}")],
            [InlineKeyboardButton(text="🔄 بررسی و تایید عضویت", callback_data="check_channel_membership")],
        ])
        msg_text = (
            f"🔒 <b>عضویت در کانال الزامی است</b>\n\n"
            f"کاربر گرامی، جهت استفاده از امکانات ربات و دریافت آخرین اخبار و اطلاعیه‌های سرورها، "
            f"لطفاً ابتدا در کانال رسمی ما عضو شوید:\n\n"
            f"📢 <b>کانال:</b> <code>@{channel}</code>\n\n"
            f"<i>پس از عضویت، دکمه «بررسی و تایید عضویت» را لمس نمایید.</i>"
        )

        if isinstance(event, CallbackQuery):
            await event.answer("⚠️ لطفاً ابتدا در کانال عضو شوید.", show_alert=True)
            try:
                await event.message.edit_text(msg_text, reply_markup=kb, parse_mode="HTML")
            except Exception:
                await event.message.answer(msg_text, reply_markup=kb, parse_mode="HTML")
            return None
        elif isinstance(event, Message):
            if (event.text or "").strip().startswith("/start"):
                try:
                    import html as _html
                    from datetime import datetime, timezone
                    from app.database.models.audit import AuditLog
                    from app.bot.utils.notifications import notify_all_admins

                    db_session = data.get("db_session")
                    db_user = data.get("db_user")
                    if db_session is not None and db_user is not None:
                        raw_full_name = f"{db_user.first_name or ''} {db_user.last_name or ''}".strip() or "کاربر بدون نام"
                        full_name = _html.escape(raw_full_name)
                        uname = f"@{db_user.username}" if db_user.username else "بدون یوزرنیم"
                        role_val = db_user.role.value if hasattr(db_user.role, "value") else str(db_user.role)
                        now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

                        db_session.add(AuditLog(
                            actor_id=db_user.telegram_id,
                            actor_role=role_val,
                            action="USER_STARTED_BOT",
                            target_type="User",
                            target_id=str(db_user.id),
                            details=f"استارت ربات (در انتظار عضویت در کانال) توسط {raw_full_name} ({uname})",
                        ))
                        await db_session.commit()

                        admin_msg = (
                            f"🤖 <b>استارت ربات (در انتظار عضویت در کانال):</b>\n\n"
                            f"▫️ <b>نام:</b> {full_name}\n"
                            f"▫️ <b>یوزرنیم:</b> {uname}\n"
                            f"▫️ <b>شناسه عددی (Chat ID):</b> <code>{db_user.telegram_id}</code>\n"
                            f"▫️ <b>وضعیت:</b> در انتظار عضویت در کانال\n"
                            f"▫️ <b>تاریخ و زمان:</b> <code>{now_utc_str}</code>"
                        )
                        await notify_all_admins(bot=bot, db_session=db_session, text=admin_msg)
                except Exception as exc:
                    logger.warning(f"Error logging channel-locked /start: {exc}")
            await event.answer(msg_text, reply_markup=kb, parse_mode="HTML")
            return None

        return None

    async def _is_channel_member(self, bot: Bot, channel_chat_id: str, user_id: int) -> bool:
        """Query Telegram API to check if user is in channel."""
        try:
            member = await bot.get_chat_member(chat_id=channel_chat_id, user_id=user_id)
            status = getattr(member, "status", "")
            return status in ("creator", "administrator", "member", "restricted")
        except Exception as e:
            logger.warning(
                f"Could not verify membership in {channel_chat_id} for user {user_id}: {e}. (Ensure bot is admin in channel)"
            )
            return False

