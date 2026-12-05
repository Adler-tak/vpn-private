"""Stops customers' purchase actions while maintenance mode is on (admins are exempt)."""
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message

from app.core.config import settings
from app.services import maintenance


class MaintenanceMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        callback = event.data if isinstance(event, CallbackQuery) else ""
        text = event.text if isinstance(event, Message) else ""
        if maintenance.blocks(text or "", callback or "") and await maintenance.is_on():
            user = data.get("event_from_user")
            admins = [str(a) for a in getattr(settings, "ADMIN_TELEGRAM_IDS", [])]
            if not user or str(user.id) not in admins:
                if isinstance(event, CallbackQuery):
                    return await event.answer(maintenance.MESSAGE[:200], show_alert=True)
                return await event.answer(maintenance.MESSAGE)
        return await handler(event, data)
