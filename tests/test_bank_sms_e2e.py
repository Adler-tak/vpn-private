"""End-to-end tests for android_income_sms_gateway_webhook integration on /api/v1/payments/bank-sms/webhook."""

from unittest.mock import AsyncMock, patch
import pytest
from fastapi.testclient import TestClient

from app.api.main import app


@pytest.fixture
def client():
    return TestClient(app)


def test_bank_sms_webhook_rejects_bad_secret(client):
    with patch(
        "app.services.settings_service.SettingsService.get_value_async",
        new=AsyncMock(return_value="test-secret-123"),
    ):
        resp = client.post(
            "/api/v1/payments/bank-sms/webhook",
            headers={"X-Bank-SMS-Secret": "wrong-secret"},
            json={
                "from": "BankMellat",
                "text": "واریز مبلغ 150,000 تومان به حساب شما",
                "sentStamp": 1734150000000,
                "receivedStamp": 1734150001000,
                "sim": "SIM1",
            },
        )
    assert resp.status_code == 403
    assert resp.json()["error"] == "bad_secret"


def test_bank_sms_webhook_accepts_android_gateway_deposit_payload(client):
    async def mock_setting(key, default=""):
        if key == "BANK_SMS_SECRET":
            return "test-secret-123"
        if key == "BANK_SMS_ENABLED":
            return "true"
        if key == "BANK_SMS_ALLOWED_SENDERS":
            return ""
        if key == "BANK_SMS_MATCH_WINDOW_MINUTES":
            return "180"
        return default

    with patch(
        "app.services.settings_service.SettingsService.get_value_async",
        new=AsyncMock(side_effect=mock_setting),
    ):
        resp = client.post(
            "/api/v1/payments/bank-sms/webhook",
            headers={"X-Bank-SMS-Secret": "test-secret-123"},
            json={
                "from": "BankMellat",
                "text": "بانک ملت\nواریز: 250,123 تومان\nمانده: 1,500,000 تومان",
                "sentStamp": 1734150000000,
                "receivedStamp": 1734150001000,
                "sim": "SIM1",
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True


def test_bank_sms_webhook_ignores_non_deposit_sms(client):
    async def mock_setting(key, default=""):
        if key == "BANK_SMS_SECRET":
            return "test-secret-123"
        if key == "BANK_SMS_ENABLED":
            return "true"
        return default

    with patch(
        "app.services.settings_service.SettingsService.get_value_async",
        new=AsyncMock(side_effect=mock_setting),
    ):
        resp = client.post(
            "/api/v1/payments/bank-sms/webhook",
            headers={"X-Bank-SMS-Secret": "test-secret-123"},
            json={
                "from": "BankMellat",
                "text": "برداشت مبلغ 50,000 تومان از حساب شما",
                "sentStamp": 1734150000000,
                "receivedStamp": 1734150001000,
                "sim": "SIM1",
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data.get("matched") is not True
