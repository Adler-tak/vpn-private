"""Tests verifying Telegram Mini App is deactivated everywhere when MINIAPP_ENABLED is False."""

from fastapi.testclient import TestClient

from app.api.main import app
from app.bot.keyboards.default import (
    get_effective_webapp_url,
    get_main_inline_keyboard,
    get_main_reply_keyboard,
    is_miniapp_enabled,
)


def test_miniapp_disabled_by_default():
    assert is_miniapp_enabled() is False
    assert get_effective_webapp_url() == ""


def test_bot_keyboards_have_no_webapp_buttons():
    reply_kb = get_main_reply_keyboard(is_admin=True, is_reseller=True)
    for row in reply_kb.keyboard:
        for btn in row:
            assert btn.web_app is None

    inline_kb = get_main_inline_keyboard(is_admin=True, is_reseller=True)
    for row in inline_kb.inline_keyboard:
        for btn in row:
            assert btn.web_app is None


def test_miniapp_http_routes_return_404():
    client = TestClient(app)
    for path in ("/app", "/webapp", "/mini-app", "/static/webapp.html", "/api/v1/webapp/user"):
        resp = client.get(path)
        assert resp.status_code == 404, f"Expected 404 for {path}, got {resp.status_code}"
