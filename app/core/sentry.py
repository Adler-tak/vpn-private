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

    enable_logs = bool(getattr(settings, "SENTRY_ENABLE_LOGS", True))
    integrations = []
    if enable_logs:
        try:
            from sentry_sdk.integrations.logging import LoggingIntegration
            integrations.append(
                LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)
            )
        except Exception:
            pass

    traces_rate = float(getattr(settings, "SENTRY_TRACES_SAMPLE_RATE", 0.2) or 0.0)
    profiles_rate = float(getattr(settings, "SENTRY_PROFILES_SAMPLE_RATE", 0.2) or 0.0)
    base_kwargs: Dict[str, Any] = {
        "dsn": dsn,
        "environment": getattr(settings, "ENVIRONMENT", "production"),
        "traces_sample_rate": traces_rate,
        "before_send": _scrub_event,
        "integrations": integrations,
    }
    if profiles_rate > 0:
        base_kwargs["profile_session_sample_rate"] = profiles_rate
        base_kwargs["profile_lifecycle"] = "trace"

    try:
        try:
            sentry_sdk.init(
                **base_kwargs,
                data_collection={"user_info": False},
                enable_logs=enable_logs,
            )
        except TypeError:
            fallback_kwargs = {
                k: v
                for k, v in base_kwargs.items()
                if k not in ("profile_session_sample_rate", "profile_lifecycle")
            }
            try:
                sentry_sdk.init(**fallback_kwargs, data_collection={"user_info": False})
            except TypeError:
                sentry_sdk.init(**fallback_kwargs, send_default_pii=False)
        sentry_sdk.set_tag("service", service_name)
    except Exception as exc:
        logger.error("Sentry init failed: %s", exc)
        return False
    logger.info(f"Sentry initialized for service={service_name}")
    return True


def record_metric(name: str, value: float = 1.0, kind: str = "count") -> None:
    """Safely emit a Sentry metric without ever raising."""
    try:
        from sentry_sdk import metrics
        if kind == "gauge":
            metrics.gauge(name, value)
        elif kind == "distribution":
            metrics.distribution(name, value)
        else:
            metrics.count(name, value)
    except Exception:
        pass


def capture_exception(exc: BaseException, **tags: str) -> None:
    """Safely forward an exception to Sentry."""
    try:
        import sentry_sdk
        if tags:
            with sentry_sdk.push_scope() as scope:
                for k, v in tags.items():
                    scope.set_tag(k, v)
                sentry_sdk.capture_exception(exc)
        else:
            sentry_sdk.capture_exception(exc)
    except Exception:
        pass
