"""USD-based plan pricing.

A plan may be priced in USD; its Toman/Rial price (Product.price_irr, which the bot,
mini-app and orders already use) is recalculated whenever the USD rate changes.
The rate is either typed by the admin or read from Bonbast's official (paid) API.
"""
import json
import logging
import math
import time
import uuid
from typing import Any, Dict, Optional

import httpx

from app.core.security import decrypt_credential, encrypt_credential
from app.database.models.product import Product
from app.services.settings_service import SettingsService

logger = logging.getLogger(__name__)

BONBAST_API = "https://bonbast.com/api/"
MIN_RATE, MAX_RATE = 1_000, 100_000_000
MAX_AUTO_JUMP = 0.30  # a bigger change than this is treated as a bad reading


async def _get(key: str, default: str = "") -> str:
    value = await SettingsService.get_value_async(key, default)
    return str(value) if value not in (None, "") else default


def _number(value: Any) -> int:
    try:
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return 0


async def get_usd_prices() -> Dict[str, float]:
    try:
        data = json.loads(await _get("PRODUCT_USD_PRICES", "{}"))
        return {str(k): float(v) for k, v in data.items()}
    except (ValueError, AttributeError, TypeError):
        return {}


async def get_config() -> Dict[str, Any]:
    mode = "auto" if await _get("USD_RATE_MODE") == "auto" else "manual"
    manual = _number(await _get("USD_RATE_MANUAL"))
    auto = _number(await _get("USD_RATE_AUTO"))
    return {
        "mode": mode,
        "manual_rate": manual,
        "auto_rate": auto,
        "auto_updated_at": _number(await _get("USD_RATE_AUTO_AT")),
        "effective_rate": auto if mode == "auto" else manual,
        "api_username": await _get("BONBAST_API_USERNAME"),
        "has_api_key": bool(await _get("BONBAST_API_KEY_ENC")),
    }


def toman_price(usd: float, rate: int) -> int:
    """Rounded up to the next 1,000 Toman."""
    return int(math.ceil(round(usd * rate, 2) / 1000.0)) * 1000


async def set_usd_price(product_id: Any, usd: Optional[float]) -> None:
    prices = await get_usd_prices()
    if usd and usd > 0:
        prices[str(product_id)] = float(usd)
    else:
        prices.pop(str(product_id), None)
    await SettingsService.set_value("PRODUCT_USD_PRICES", json.dumps(prices), category="pricing")


async def apply_usd_prices(db) -> int:
    """Rewrite the Rial price of every USD-priced plan. Returns how many changed."""
    rate = (await get_config())["effective_rate"]
    if rate < MIN_RATE:
        return 0
    changed = 0
    for product_id, usd in (await get_usd_prices()).items():
        try:
            product = await db.get(Product, uuid.UUID(product_id))
        except ValueError:
            continue
        if product and usd > 0:
            price_irr = toman_price(usd, rate) * 10
            if product.price_irr != price_irr:
                product.price_irr = price_irr
                changed += 1
    if changed:
        await db.commit()
    return changed


async def save_config(mode: str, manual_rate: Optional[int], api_username: Optional[str], api_key: Optional[str]) -> None:
    if mode not in ("manual", "auto"):
        raise ValueError("حالت نرخ دلار نامعتبر است.")
    if manual_rate and not MIN_RATE <= manual_rate <= MAX_RATE:
        raise ValueError("نرخ دلار واردشده منطقی نیست. نرخ را به تومان وارد کنید.")
    await SettingsService.set_value("USD_RATE_MODE", mode, category="pricing")
    if manual_rate is not None:
        await SettingsService.set_value("USD_RATE_MANUAL", manual_rate, category="pricing")
    if api_username is not None:
        await SettingsService.set_value("BONBAST_API_USERNAME", api_username.strip(), category="pricing")
    if api_key:  # empty means "keep the stored key"
        await SettingsService.set_value("BONBAST_API_KEY_ENC", encrypt_credential(api_key.strip()), category="pricing")


async def refresh_auto_rate() -> int:
    """Read the USD sell rate (Toman) from the Bonbast API and store it."""
    username = await _get("BONBAST_API_USERNAME")
    encrypted = await _get("BONBAST_API_KEY_ENC")
    if not username or not encrypted:
        raise ValueError("نام کاربری و کلید API سایت Bonbast وارد نشده است.")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(BONBAST_API + username, data={"hash": decrypt_credential(encrypted)})
        response.raise_for_status()
        rate = _number(response.json().get("usd1"))
    except Exception as exc:
        logger.warning(f"Bonbast rate request failed: {type(exc).__name__}")
        raise ValueError("دریافت نرخ از Bonbast ناموفق بود. نام کاربری و کلید API را بررسی کنید.") from None
    if not MIN_RATE <= rate <= MAX_RATE:
        raise ValueError("پاسخ Bonbast نرخ معتبری نداشت.")
    previous = _number(await _get("USD_RATE_AUTO"))
    if previous and abs(rate - previous) / previous > MAX_AUTO_JUMP:
        raise ValueError(f"نرخ دریافتی ({rate:,}) بیش از ۳۰٪ با نرخ قبلی فرق دارد و اعمال نشد.")
    await SettingsService.set_value("USD_RATE_AUTO", rate, category="pricing")
    await SettingsService.set_value("USD_RATE_AUTO_AT", int(time.time()), category="pricing")
    return rate
