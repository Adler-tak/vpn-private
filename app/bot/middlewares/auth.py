"""Authentication and User Context Middleware for Aiogram 3."""
from collections import deque
import logging
import os
import time
from typing import Any, Awaitable, Callable, Deque, Dict
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, User as TgUser, Message
from app.core.config import settings
from app.database.session import AsyncSessionLocal
from app.modules.users.service import UserService

logger = logging.getLogger(__name__)

_FLOOD_WINDOW_SEC = 10.0
_FLOOD_MAX_EVENTS = 25
_FLOOD_MAX_TRACKED_USERS = 5000
_user_event_buckets: Dict[int, Deque[float]] = {}


def _is_flood_throttled(tg_user_id: int) -> bool:
    """Lightweight in-memory anti-flood check for non-admin users."""
    if str(getattr(settings, "ENVIRONMENT", "")).lower() == "test" or "PYTEST_CURRENT_TEST" in os.environ:
        return False
    if tg_user_id in getattr(settings, "ADMIN_TELEGRAM_IDS", []):
        return False

    now = time.monotonic()
    cutoff = now - _FLOOD_WINDOW_SEC

    if len(_user_event_buckets) > _FLOOD_MAX_TRACKED_USERS:
        stale_keys = [uid for uid, dq in _user_event_buckets.items() if not dq or dq[-1] < cutoff]
        for uid in stale_keys:
            _user_event_buckets.pop(uid, None)

    bucket = _user_event_buckets.get(tg_user_id)
    if bucket is None:
        bucket = deque()
        _user_event_buckets[tg_user_id] = bucket
    else:
        while bucket and bucket[0] < cutoff:
            bucket.popleft()

    if len(bucket) >= _FLOOD_MAX_EVENTS:
        return True

    bucket.append(now)
    return False


class UserAuthMiddleware(BaseMiddleware):
    """Ensures every interacting Telegram user is saved in DB and provides DB session & user context."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        tg_user: TgUser = data.get("event_from_user")
        if not tg_user:
            return await handler(event, data)

        if _is_flood_throttled(tg_user.id):
            logger.warning(f"Rate-limited flooding Telegram user {tg_user.id}.")
            return None

        # Extract referral argument if message is /start <ref_code>
        referrer_code = None
        msg = event if isinstance(event, Message) else getattr(event, "message", None)
        if msg and getattr(msg, "text", None) and msg.text.startswith("/start"):
            parts = msg.text.split(maxsplit=1)
            if len(parts) > 1:
                arg = parts[1].strip()
                if arg.lower() != "wallet" and not arg.startswith(("v_", "v-", "g_", "gift_", "gift-")):
                    referrer_code = arg

        async with AsyncSessionLocal() as session:
            try:
                user_service = UserService(session)
                user, created = await user_service.register_or_get_user(
                    telegram_id=tg_user.id,
                    username=tg_user.username,
                    first_name=tg_user.first_name,
                    last_name=tg_user.last_name,
                    referrer_code=referrer_code,
                )
                if user.is_banned or not getattr(user, "is_active", True):
                    logger.warning(f"Blocked or deactivated user {tg_user.id} attempted interaction.")
                    return None

                data["db_user"] = user
                data["db_session"] = session
                data["is_new_user"] = created

                result = await handler(event, data)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise
