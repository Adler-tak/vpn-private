"""Phase 3: Unified multi-panel adapters for Marzban, PasarGuard, Remnawave, Hiddify, and S-UI."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

import httpx

SUPPORTED_PANEL_TYPES = ("3x-ui", "marzban", "pasarguard", "remnawave", "hiddify", "s-ui")


class BasePanelAdapter(ABC):
    """Abstract interface for external VPN panel backends."""

    def __init__(self, base_url: str, token: str = "", username: str = "", password: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.username = username
        self.password = password

    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if the panel API is reachable."""

    @abstractmethod
    async def create_client(self, email: str, uuid_str: str, traffic_gb: int, days: int) -> Dict[str, Any]:
        """Provision a client on the remote panel."""

    @abstractmethod
    async def delete_client(self, identifier: str) -> bool:
        """Remove a client from the remote panel."""

    @abstractmethod
    async def get_client_traffic(self, identifier: str) -> Dict[str, int]:
        """Return {'used_bytes': int, 'limit_bytes': int}."""


class MarzbanAdapter(BasePanelAdapter):
    async def health_check(self) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.base_url}/api/system", headers=self._headers())
            return r.status_code == 200

    async def create_client(self, email: str, uuid_str: str, traffic_gb: int, days: int) -> Dict[str, Any]:
        payload = {"username": email, "data_limit": traffic_gb * (1024 ** 3), "proxies": {"vless": {"id": uuid_str}}}
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(f"{self.base_url}/api/user", json=payload, headers=self._headers())
            return {"ok": r.status_code in (200, 201), "status_code": r.status_code, "data": r.json() if r.content else {}}

    async def delete_client(self, identifier: str) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.delete(f"{self.base_url}/api/user/{identifier}", headers=self._headers())
            return r.status_code in (200, 204)

    async def get_client_traffic(self, identifier: str) -> Dict[str, int]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.base_url}/api/user/{identifier}", headers=self._headers())
            data = r.json() if r.status_code == 200 else {}
            return {"used_bytes": int(data.get("used_traffic", 0)), "limit_bytes": int(data.get("data_limit", 0))}


class PasarGuardAdapter(MarzbanAdapter):
    """PasarGuard shares Marzban-compatible REST endpoints with /api/user."""


class RemnawaveAdapter(BasePanelAdapter):
    async def health_check(self) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.base_url}/api/system/stats", headers=self._headers())
            return r.status_code == 200

    async def create_client(self, email: str, uuid_str: str, traffic_gb: int, days: int) -> Dict[str, Any]:
        payload = {"username": email, "vlessUuid": uuid_str, "trafficLimitBytes": traffic_gb * (1024 ** 3)}
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(f"{self.base_url}/api/users", json=payload, headers=self._headers())
            return {"ok": r.status_code in (200, 201), "status_code": r.status_code, "data": r.json() if r.content else {}}

    async def delete_client(self, identifier: str) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.delete(f"{self.base_url}/api/users/{identifier}", headers=self._headers())
            return r.status_code in (200, 204)

    async def get_client_traffic(self, identifier: str) -> Dict[str, int]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.base_url}/api/users/{identifier}", headers=self._headers())
            data = r.json() if r.status_code == 200 else {}
            return {"used_bytes": int(data.get("usedTrafficBytes", 0)), "limit_bytes": int(data.get("trafficLimitBytes", 0))}


class HiddifyAdapter(BasePanelAdapter):
    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.token:
            headers["Hiddify-API-Key"] = self.token
        return headers

    async def health_check(self) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.base_url}/api/v2/admin/server_status/", headers=self._headers())
            return r.status_code == 200

    async def create_client(self, email: str, uuid_str: str, traffic_gb: int, days: int) -> Dict[str, Any]:
        payload = {"name": email, "uuid": uuid_str, "usage_limit_GB": traffic_gb, "package_days": days}
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(f"{self.base_url}/api/v2/admin/user/", json=payload, headers=self._headers())
            return {"ok": r.status_code in (200, 201), "status_code": r.status_code, "data": r.json() if r.content else {}}

    async def delete_client(self, identifier: str) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.delete(f"{self.base_url}/api/v2/admin/user/{identifier}/", headers=self._headers())
            return r.status_code in (200, 204)

    async def get_client_traffic(self, identifier: str) -> Dict[str, int]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.base_url}/api/v2/admin/user/{identifier}/", headers=self._headers())
            data = r.json() if r.status_code == 200 else {}
            return {
                "used_bytes": int(float(data.get("current_usage_GB", 0)) * (1024 ** 3)),
                "limit_bytes": int(float(data.get("usage_limit_GB", 0)) * (1024 ** 3)),
            }


class SUIAdapter(BasePanelAdapter):
    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.token:
            headers["Token"] = self.token
        return headers

    async def health_check(self) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.base_url}/apiv2/status", headers=self._headers())
            return r.status_code == 200

    async def create_client(self, email: str, uuid_str: str, traffic_gb: int, days: int) -> Dict[str, Any]:
        payload = {"name": email, "volume": traffic_gb * (1024 ** 3), "expiry": days}
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(f"{self.base_url}/apiv2/clients", json=payload, headers=self._headers())
            return {"ok": r.status_code in (200, 201), "status_code": r.status_code, "data": r.json() if r.content else {}}

    async def delete_client(self, identifier: str) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.delete(f"{self.base_url}/apiv2/clients/{identifier}", headers=self._headers())
            return r.status_code in (200, 204)

    async def get_client_traffic(self, identifier: str) -> Dict[str, int]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.base_url}/apiv2/clients/{identifier}", headers=self._headers())
            data = r.json() if r.status_code == 200 else {}
            return {"used_bytes": int(data.get("up", 0)) + int(data.get("down", 0)), "limit_bytes": int(data.get("volume", 0))}


_ADAPTER_MAP = {
    "marzban": MarzbanAdapter,
    "pasarguard": PasarGuardAdapter,
    "remnawave": RemnawaveAdapter,
    "hiddify": HiddifyAdapter,
    "s-ui": SUIAdapter,
}


def get_panel_adapter(
    panel_type: str,
    base_url: str,
    token: str = "",
    username: str = "",
    password: str = "",
) -> BasePanelAdapter:
    """Factory returning the matching multi-panel adapter."""
    key = (panel_type or "").strip().lower()
    cls = _ADAPTER_MAP.get(key)
    if not cls:
        raise ValueError(f"Unsupported panel_type: {panel_type}")
    return cls(base_url=base_url, token=token, username=username, password=password)
