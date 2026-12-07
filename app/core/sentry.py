"""Optional, privacy-hardened Sentry error tracking integration."""
import logging
from typing import Any, Dict

from app.core.config import settings

logger = logging.getLogger(__name__)

_SENSITIVE_HEADERS = frozenset({
    "authorization",
    "cookie",
    "set-cookie",
    "x-telegram-init-data",
    "x-subscription-token",
})
_SENSITIVE_KEYS = (
    "password",
    "token",
    "secret",
    "api_key",
    "passphrase",
    "private_key",
)


def _scrub_dict(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    cleaned = {}
    for k, v in data.items():
        k_low = str(k).lower()
        if any(s in k_low for s in _SENSITIVE_KEYS):
            cleaned[k] = "[REDACTED]"
        elif isinstance(v, dict):
            cleaned[k] = _scrub_dict(v)
        else:
            cleaned[k] = v
    return cleaned


def _scrub_event(event: Dict[str, Any], hint: Dict[str, Any]) -> Dict[str, Any]:
    """Strip sensitive auth headers and secret fields before sending to Sentry."""
    req = event.get("request")
    if isinstance(req, dict):
        headers = req.get("headers")
        if isinstance(headers, dict):
            req["headers"] = {
                k: ("[REDACTED]" if str(k).lower() in _SENSITIVE_HEADERS else v)
                for k, v in headers.items()
            }
        if "cookies" in req:
            req["cookies"] = "[REDACTED]"

    if isinstance(event.get("extra"), dict):
        event["extra"] = _scrub_dict(event["extra"])
    if isinstance(event.get("contexts"), dict):
        event["contexts"] = _scrub_dict(event["contexts"])
    return event


def init_sentry(service_name: str = "vpn-api") -> bool:
    """Initialize Sentry SDK if SENTRY_DSN is configured."""
    dsn = (getattr(settings, "SENTRY_DSN", "") or "").strip()
    if not dsn:
        return False

    try:
        import sentry_sdk
    except ImportError:
        logger.warning("SENTRY_DSN is set but sentry-sdk is not installed.")
        return False

    sample_rate = float(getattr(settings, "SENTRY_TRACES_SAMPLE_RATE", 0.0) or 0.0)
    common_kwargs = {
        "dsn": dsn,
        "environment": getattr(settings, "ENVIRONMENT", "production"),
        "traces_sample_rate": sample_rate,
        "before_send": _scrub_event,
    }
    try:
        try:
            sentry_sdk.init(**common_kwargs, data_collection={"user_info": False})
        except TypeError:
            sentry_sdk.init(**common_kwargs, send_default_pii=False)
        sentry_sdk.set_tag("service", service_name)
    except Exception as exc:
        logger.error("Sentry init failed: %s", exc)
        return False
    logger.info(f"Sentry initialized for service={service_name}")
    return True
