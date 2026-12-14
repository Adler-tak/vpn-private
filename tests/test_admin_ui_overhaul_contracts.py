"""Focused regression tests for Admin Web Panel UI/UX overhaul contracts."""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import re

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "app" / "static"
ADMIN_HTML = STATIC_DIR / "admin.html"
ADMIN_JS = STATIC_DIR / "admin.js"
ADMIN_UI_JS = STATIC_DIR / "admin_ui.js"
ADMIN_EXTRA_JS = STATIC_DIR / "admin_extra.js"
ADMIN_THEME_CSS = STATIC_DIR / "admin_theme.css"
ADMIN_I18N_EN = STATIC_DIR / "admin_i18n_en.json"

ALL_16_TABS = [
    "dashboard",
    "payments",
    "users",
    "subscriptions",
    "tickets",
    "servers",
    "products",
    "payment-gateways",
    "vouchers",
    "resellers",
    "telegram-bot",
    "referrals",
    "lucky-wheel",
    "flash-sale",
    "settings",
    "audit-logs",
]

ALL_34_MODALS = [
    "modal-add-reseller",
    "modal-edit-reseller",
    "modal-referral-users",
    "modal-adjust-balance",
    "modal-direct-message",
    "modal-ticket-chat",
    "modal-change-username",
    "modal-quick-create-sub",
    "modal-nextgen-features",
    "modal-assign-sub-user",
    "modal-sub-details",
    "modal-product",
    "modal-extend-sub",
    "modal-create-coupon",
    "modal-add-panel",
    "modal-edit-panel",
    "modal-pia-login",
    "modal-windscribe-login",
    "modal-windscribe-config",
    "modal-server-clients",
    "modal-receipt-lightbox",
    "modal-google-auth",
    "modal-add-bank-card",
    "modal-add-sep-gateway",
    "modal-add-idpay-gateway",
    "modal-add-zarinpal-gateway",
    "modal-add-stripe-gateway",
    "modal-add-crypto-gateway",
    "modal-add-telegram-bot",
    "modal-generate-voucher",
    "modal-upload-vouchers",
    "modal-manual-add-vouchers",
    "modal-edit-voucher",
    "ctrlk-modal",
]


@pytest.fixture(scope="module")
def admin_html_text() -> str:
    return ADMIN_HTML.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def admin_html_markup(admin_html_text: str) -> str:
    no_scripts = re.sub(r"<script[\s\S]*?</script>", "", admin_html_text)
    return re.sub(r"<style[\s\S]*?</style>", "", no_scripts)


def test_inline_admin_ui_and_markers(admin_html_text: str):
    from app.api.main import _inline_admin_ui

    lines = admin_html_text.splitlines()
    assert "<!--ADMIN_UI-->" in lines[469], f"Expected <!--ADMIN_UI--> at line 470, got {lines[469]!r}"
    assert 'id="login-username"' in lines[494]
    assert 'placeholder="نام کاربری مدیریت"' in lines[494]
    assert "value=" not in lines[494]
    assert "<!--ADMIN_JS-->" in admin_html_text

    rendered = _inline_admin_ui(ADMIN_HTML)
    assert "<!--ADMIN_UI-->" not in rendered
    assert "<!--ADMIN_JS-->" not in rendered

    css_text = ADMIN_THEME_CSS.read_text(encoding="utf-8")
    ui_text = ADMIN_UI_JS.read_text(encoding="utf-8")
    extra_text = ADMIN_EXTRA_JS.read_text(encoding="utf-8")
    js_text = ADMIN_JS.read_text(encoding="utf-8")
    i18n_snippet = ADMIN_I18N_EN.read_text(encoding="utf-8").replace("</", "<\\/").strip()[:120]

    assert css_text.strip()[:120] in rendered
    assert ui_text.strip()[:120] in rendered
    assert extra_text.strip()[:120] in rendered
    assert js_text.strip()[:120] in rendered
    assert "window.ADMIN_I18N_EN =" in rendered
    assert i18n_snippet in rendered


def test_no_legacy_sliders_no_duplicate_ids_and_valid_toggles(admin_html_text: str, admin_html_markup: str):
    assert "peer-checked:after:translate-x-full" not in admin_html_text

    ids = re.findall(r'\bid=["\']([^"\']+)["\']', admin_html_markup)
    dups = {k: v for k, v in Counter(ids).items() if v > 1}
    assert not dups, f"Duplicate HTML id attributes found: {dups}"

    checkbox_ids = set(re.findall(r'<input[^>]*type=["\']checkbox["\'][^>]*id=["\']([^"\']+)["\']', admin_html_markup))
    checkbox_ids |= set(re.findall(r'<input[^>]*id=["\']([^"\']+)["\'][^>]*type=["\']checkbox["\']', admin_html_markup))
    toggle_targets = re.findall(r'data-rtl-toggle-for=["\']([^"\']+)["\']', admin_html_markup)
    assert len(toggle_targets) >= 15
    missing = [t for t in toggle_targets if t not in checkbox_ids]
    assert not missing, f"Toggle buttons missing backing checkbox: {missing}"


def test_all_16_tabs_34_modals_and_subtab_pairs(admin_html_markup: str):
    for tab in ALL_16_TABS:
        assert f'id="nav-{tab}"' in admin_html_markup, f"Missing nav-{tab}"
        assert f'id="tab-{tab}-view"' in admin_html_markup, f"Missing tab-{tab}-view"

    for mid in ALL_34_MODALS:
        assert f'id="{mid}"' in admin_html_markup, f"Missing modal #{mid}"

    class SubtabParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.groups = {}
            self.stack = []

        def handle_starttag(self, tag, attrs):
            d = dict(attrs)
            if "data-subtab-group" in d:
                g = d["data-subtab-group"]
                self.groups.setdefault(g, {"btns": [], "panes": []})
                self.stack.append(g)
            elif self.stack:
                self.stack.append(self.stack[-1])
            if "data-subtab-btn" in d and self.stack:
                self.groups[self.stack[-1]]["btns"].append(d["data-subtab-btn"])
            if "data-subtab-pane" in d and self.stack:
                self.groups[self.stack[-1]]["panes"].append(d["data-subtab-pane"])

        def handle_endtag(self, tag):
            if self.stack:
                self.stack.pop()

    parser = SubtabParser()
    parser.feed(admin_html_markup)
    assert len(parser.groups) == 8
    for grp, data in parser.groups.items():
        assert data["btns"], f"Subtab group {grp} has no buttons"
        assert data["btns"] == data["panes"], f"Subtab mismatch in {grp}: btns={data['btns']} vs panes={data['panes']}"
        assert len(data["btns"]) == len(set(data["btns"])), f"Duplicate subtab keys in {grp}"


def test_modal_and_form_js_contracts(admin_html_text: str):
    # #modal-sub-details clipboard targets
    sub_modal_idx = admin_html_text.find('id="modal-sub-details"')
    assert sub_modal_idx != -1
    sub_modal_slice = admin_html_text[sub_modal_idx:sub_modal_idx + 2000]
    assert "copyToClipboard('modal-sub-url')" in sub_modal_slice
    assert "copyToClipboard('modal-sub-direct')" in sub_modal_slice

    # #prod-active uses .checked + syncRtlToggleButton
    assert 'id="prod-active"' in admin_html_text
    assert 'data-rtl-toggle-for="prod-active"' in admin_html_text
    assert "syncRtlToggleButton?.('prod-active')" in admin_html_text
    assert re.search(r"document\.getElementById\('prod-active'\)\?\.checked", admin_html_text)

    # #prod-currency uses lowercase irt/usd + syncProductCurrency()
    cur_idx = admin_html_text.find('id="prod-currency"')
    assert cur_idx != -1
    cur_slice = admin_html_text[cur_idx:cur_idx + 400]
    assert 'onchange="syncProductCurrency()"' in cur_slice
    assert 'value="irt"' in cur_slice
    assert 'value="usd"' in cur_slice
    assert "function syncProductCurrency()" in admin_html_text

    # #add-panel-type & #edit-panel-type use 3x-ui/vpn-ui + togglePanelAuthFields
    for sel_id in ("add-panel-type", "edit-panel-type"):
        idx = admin_html_text.find(f'id="{sel_id}"')
        assert idx != -1, f"Missing #{sel_id}"
        sl = admin_html_text[idx:idx + 400]
        assert 'value="3x-ui"' in sl
        assert 'value="vpn-ui"' in sl
        assert "togglePanelAuthFields" in sl
    assert "function togglePanelAuthFields(" in admin_html_text

    # #edit-voucher-status uses unused/used
    vs_idx = admin_html_text.find('id="edit-voucher-status"')
    assert vs_idx != -1
    vs_slice = admin_html_text[vs_idx:vs_idx + 400]
    assert 'value="unused"' in vs_slice
    assert 'value="used"' in vs_slice


def test_external_js_and_css_contracts():
    js_text = ADMIN_JS.read_text(encoding="utf-8")
    assert "/api/v1/admin/payments/gateways" in js_text
    assert "/api/v1/admin/payment-gateways" not in js_text
    assert "QUICK_ACTIONS" in js_text
    render_idx = js_text.find("function render(query)")
    assert render_idx != -1
    assert "QUICK_ACTIONS" in js_text[render_idx:render_idx + 600]

    extra_text = ADMIN_EXTRA_JS.read_text(encoding="utf-8")
    badge_idx = extra_text.find("function setBadge(")
    assert badge_idx != -1
    assert "existing.hidden = false;" in extra_text[badge_idx:badge_idx + 500]

    ui_text = ADMIN_UI_JS.read_text(encoding="utf-8")
    assert "new CustomEvent('subtabchange'" in ui_text

    css_text = ADMIN_THEME_CSS.read_text(encoding="utf-8")
    assert ":where(.global-search input)" in css_text
    gs_idx = css_text.find(":where(.global-search input)")
    gs_slice = css_text[gs_idx:gs_idx + 600]
    assert "padding-inline-start: 2.25rem;" in gs_slice
    assert "padding-inline-end:" in gs_slice
    assert "4.5rem" in gs_slice
