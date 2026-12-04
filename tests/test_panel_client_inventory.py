import json

from app.integrations.xui.inventory import base_email, collect_clients


def _inbound(inbound_id, clients, stats=(), enable=True):
    return {
        "id": inbound_id, "remark": f"ib{inbound_id}", "protocol": "vless", "enable": enable,
        "settings": json.dumps({"clients": clients}), "clientStats": list(stats),
    }


def test_merges_inbounds_and_hides_credentials():
    client = {"email": "ali", "id": "secret-uuid", "subId": "secret-sub", "totalGB": 100, "expiryTime": 5}
    stat = {"email": "ali", "up": 10, "down": 20}
    rows = collect_clients([_inbound(1, [client], [stat]), _inbound(2, [client], [stat])])
    assert len(rows) == 1
    assert rows[0]["inbounds"] == ["ib1", "ib2"]
    assert rows[0]["used_bytes"] == 30
    assert rows[0]["limit_bytes"] == 100
    assert "secret" not in json.dumps(rows)


def test_disabled_and_malformed_input():
    rows = collect_clients([_inbound(1, [{"email": "x", "enable": False}]), None, {"id": 3, "settings": "not json"}])
    assert [(r["email"], r["enabled"]) for r in rows] == [("x", False)]


def test_base_email_strips_legacy_suffix():
    assert base_email("Ali_inb4@vpn") == "ali@vpn"
    assert base_email("ali_inb12") == "ali"
