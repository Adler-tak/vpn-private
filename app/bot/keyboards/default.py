"""Default Persian Reply Keyboards."""
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
)
from app.bot.locales.fa import MAIN_MENU_BTNS
from app.core.config import settings


def is_miniapp_enabled() -> bool:
    """Return True only when Telegram Mini App is explicitly enabled."""
    try:
        from app.services.settings_service import SettingsService
        raw = SettingsService.get_value("MINIAPP_ENABLED", "")
        if raw != "":
            return str(raw).strip().lower() in ("true", "1", "yes", "on")
    except Exception:
        pass
    return bool(getattr(settings, "MINIAPP_ENABLED", False))


def get_effective_webapp_url() -> str:
    """Retrieve effective Mini App HTTPS URL from dynamic settings, env, or fallback."""
    if not is_miniapp_enabled():
        return ""
    try:
        from app.services.settings_service import SettingsService
        url = SettingsService.get_value("WEBAPP_URL", "") or getattr(settings, "WEBAPP_URL", "") or ""
        if not url:
            host = SettingsService.get_value("SERVER_HOST", "") or getattr(settings, "SERVER_HOST", "") or ""
            if host:
                url = f"{host.rstrip('/')}/webapp"
        return url
    except Exception:
        return getattr(settings, "WEBAPP_URL", "") or f"{settings.SERVER_HOST}/webapp"


def get_main_reply_keyboard(is_admin: bool = False, is_reseller: bool = False) -> ReplyKeyboardMarkup:
    """Build the main customer menu keyboard."""
    webapp_url = get_effective_webapp_url()
    is_valid_webapp = (
        webapp_url.startswith("https://")
        or "localhost" in webapp_url
        or "127.0.0.1" in webapp_url
    )

    keyboard = []
    if is_valid_webapp:
        keyboard.append([
            KeyboardButton(text="App", web_app=WebAppInfo(url=webapp_url)),
        ])

    keyboard.extend([
        [
            KeyboardButton(text=MAIN_MENU_BTNS["buy"]),
            KeyboardButton(text=MAIN_MENU_BTNS["my_services"]),
        ],
        [
            KeyboardButton(text=MAIN_MENU_BTNS["renew"]),
            KeyboardButton(text=MAIN_MENU_BTNS["usage"]),
        ],
        [
            KeyboardButton(text=MAIN_MENU_BTNS["wallet"]),
            KeyboardButton(text=MAIN_MENU_BTNS["voucher"]),
        ],
        [
            KeyboardButton(text=MAIN_MENU_BTNS["lucky_wheel"]),
            KeyboardButton(text=MAIN_MENU_BTNS["gift_card"]),
        ],
        [
            KeyboardButton(text=MAIN_MENU_BTNS["trial"]),
            KeyboardButton(text=MAIN_MENU_BTNS["referral"]),
        ],
        [
            KeyboardButton(text=MAIN_MENU_BTNS["support"]),
            KeyboardButton(text=MAIN_MENU_BTNS["tutorial"]),
        ],
        [
            KeyboardButton(text=MAIN_MENU_BTNS["rules"]),
        ],
    ])
    admin_row = []
    if is_reseller:
        admin_row.append(KeyboardButton(text=MAIN_MENU_BTNS["reseller"]))
    if is_admin:
        admin_row.append(KeyboardButton(text=MAIN_MENU_BTNS["admin"]))
    if admin_row:
        keyboard.append(admin_row)

    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True, is_persistent=True)


def get_user_reply_keyboard(user: object) -> ReplyKeyboardMarkup:
    """Build main reply keyboard for user, respecting admin/reseller privileges."""
    from app.core.config import settings
    from app.core.constants import UserRole

    tg_id = getattr(user, "telegram_id", None)
    role = getattr(user, "role", None)

    is_admin = False
    if tg_id is not None and tg_id in settings.ADMIN_TELEGRAM_IDS:
        is_admin = True
    elif role in (UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.FINANCE, UserRole.SUPPORT):
        is_admin = True

    is_reseller = (role == UserRole.RESELLER)
    return get_main_reply_keyboard(is_admin=is_admin, is_reseller=is_reseller)


def get_main_inline_keyboard(is_admin: bool = False, is_reseller: bool = False) -> InlineKeyboardMarkup:
    """Build the main customer menu as inline glass buttons."""
    webapp_url = get_effective_webapp_url()
    is_valid_webapp = (
        webapp_url.startswith("https://")
        or "localhost" in webapp_url
        or "127.0.0.1" in webapp_url
    )

    rows = []
    if is_valid_webapp:
        rows.append([
            InlineKeyboardButton(text="📱 مینی‌اپ و مدیریت سریع", web_app=WebAppInfo(url=webapp_url)),
        ])

    rows.extend([
        [
            InlineKeyboardButton(text=MAIN_MENU_BTNS["buy"], callback_data="menu:buy"),
            InlineKeyboardButton(text=MAIN_MENU_BTNS["my_services"], callback_data="menu:my_services"),
        ],
        [
            InlineKeyboardButton(text=MAIN_MENU_BTNS["renew"], callback_data="menu:renew"),
            InlineKeyboardButton(text=MAIN_MENU_BTNS["usage"], callback_data="menu:usage"),
        ],
        [
            InlineKeyboardButton(text=MAIN_MENU_BTNS["wallet"], callback_data="menu:wallet"),
            InlineKeyboardButton(text=MAIN_MENU_BTNS["voucher"], callback_data="menu:voucher"),
        ],
        [
            InlineKeyboardButton(text=MAIN_MENU_BTNS["lucky_wheel"], callback_data="menu:lucky_wheel"),
            InlineKeyboardButton(text=MAIN_MENU_BTNS["gift_card"], callback_data="menu:gift_card"),
        ],
        [
            InlineKeyboardButton(text=MAIN_MENU_BTNS["trial"], callback_data="menu:trial"),
            InlineKeyboardButton(text=MAIN_MENU_BTNS["referral"], callback_data="menu:referral"),
        ],
        [
            InlineKeyboardButton(text=MAIN_MENU_BTNS["support"], callback_data="menu:support"),
            InlineKeyboardButton(text=MAIN_MENU_BTNS["tutorial"], callback_data="menu:tutorial"),
        ],
        [
            InlineKeyboardButton(text=MAIN_MENU_BTNS["rules"], callback_data="menu:rules"),
        ],
    ])
    admin_row = []
    if is_reseller:
        admin_row.append(InlineKeyboardButton(text=MAIN_MENU_BTNS["reseller"], callback_data="menu:reseller"))
    if is_admin:
        admin_row.append(InlineKeyboardButton(text=MAIN_MENU_BTNS["admin"], callback_data="menu:admin"))
    if admin_row:
        rows.append(admin_row)

    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_user_inline_keyboard(user: object) -> InlineKeyboardMarkup:
    """Build main inline keyboard for user, respecting admin/reseller privileges."""
    from app.core.config import settings
    from app.core.constants import UserRole

    tg_id = getattr(user, "telegram_id", None)
    role = getattr(user, "role", None)

    is_admin = False
    if tg_id is not None and tg_id in settings.ADMIN_TELEGRAM_IDS:
        is_admin = True
    elif role in (UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.FINANCE, UserRole.SUPPORT):
        is_admin = True

    is_reseller = (role == UserRole.RESELLER)
    return get_main_inline_keyboard(is_admin=is_admin, is_reseller=is_reseller)
