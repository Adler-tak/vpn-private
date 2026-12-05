"""Maintenance mode: customers cannot buy, renew or gift; existing configs keep working."""
from app.services.settings_service import SettingsService

MESSAGE = "🛠 فروشگاه موقتاً در حال تعمیرات است. خرید و تمدید به‌زودی فعال می‌شود؛ سرویس‌های فعلی شما کار می‌کنند."

_CALLBACKS = (
    "buy_prod:", "buy_gift_prod:", "sel_loc:", "skip_coupon", "pay_method:", "open_buy_menu",
    "back_to_products", "sub_renew:", "sub_upgrade:", "sub_renew_prod:", "rnp:",
    "sub_renew_wallet:", "rnw:", "sub_renew_c2c:", "rnc:", "reseller_start_buy",
)
_TEXTS = ("🛒 خرید سرویس", "🎁 کارت هدیه تلگرامی", "کارت هدیه", "خرید هدیه", "/buy", "/gift")


async def is_on() -> bool:
    return str(await SettingsService.get_value_async("MAINTENANCE_MODE", "false")).lower() == "true"


def blocks(text: str = "", callback_data: str = "") -> bool:
    """Whether this bot message or button starts or continues a purchase."""
    if callback_data:
        return callback_data.startswith(_CALLBACKS)
    return (text or "").strip() in _TEXTS
