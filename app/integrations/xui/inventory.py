"""Read-only inventory of every client defined on a 3x-ui panel.

Credentials (client UUIDs, passwords, keys, subscription ids) are deliberately
left out of the result: it is only used for listing.
"""
import json
import re
from typing import Any, Dict, List

# suffix added when one client is copied into several inbounds on legacy panels
_LEGACY_SUFFIX = re.compile(r"_inb\d+(?=@|$)")


def base_email(email: str) -> str:
    return _LEGACY_SUFFIX.sub("", (email or "").strip()).lower()


def _as_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def collect_clients(raw_inbounds: List[Any]) -> List[Dict[str, Any]]:
    """Merge the clients of all inbounds of one panel into one row per client email."""
    rows: Dict[str, Dict[str, Any]] = {}
    for inbound in raw_inbounds or []:
        if not isinstance(inbound, dict):
            continue
        settings = _as_dict(inbound.get("settings"))
        stats = {
            str(s.get("email") or ""): s
            for s in (inbound.get("clientStats") or [])
            if isinstance(s, dict)
        }
        label = str(inbound.get("remark") or inbound.get("tag") or inbound.get("id"))
        clients = settings.get("clients") or settings.get("peers") or []
        for index, client in enumerate(clients):
            if not isinstance(client, dict):
                continue
            email = str(client.get("email") or client.get("comment") or "").strip()
            key = email or f"{inbound.get('id')}#{index}"
            stat = stats.get(email, {})
            row = rows.setdefault(key, {
                "email": email,
                "inbounds": [],
                "protocol": str(inbound.get("protocol") or "").upper(),
                "enabled": True,
                "used_bytes": 0,
                "limit_bytes": 0,
                "expiry_ms": 0,
            })
            if label not in row["inbounds"]:
                row["inbounds"].append(label)
            enabled = client.get("enable", True) and stat.get("enable", True) and inbound.get("enable", True)
            row["enabled"] = row["enabled"] and bool(enabled)
            # panels report usage per email, so the same figures repeat on every inbound
            row["used_bytes"] = max(row["used_bytes"], _as_int(stat.get("up")) + _as_int(stat.get("down")))
            row["limit_bytes"] = max(row["limit_bytes"], _as_int(client.get("totalGB")), _as_int(stat.get("total")))
            row["expiry_ms"] = row["expiry_ms"] or _as_int(client.get("expiryTime")) or _as_int(stat.get("expiryTime"))
    return list(rows.values())
