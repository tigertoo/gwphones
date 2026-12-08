"""The portal's desk phones: a tenant's admins only, its own phones only,
one per extension, and no passwords in the audit log."""
import json
import re

from test_portal_phone import PW, ext_row, world  # noqa: F401  (the two-tenant world)

MAC = "805ec0123456"


def test_staff_refused_everywhere_here(world):
    from gwportal import deskphones
    ann = world["client"]("ann")
    tried = 0
    for route in deskphones.router.routes:
        for method in route.methods - {"HEAD"}:
            path = re.sub(r"\{[^}]+\}", MAC, route.path)
            r = ann.request(method, path, json={"mac": MAC, "ext": "201"})
            assert r.status_code == 403, (method, route.path, r.status_code)
            tried += 1
    assert tried == 7


def test_add_move_and_view(world):
    admin = world["client"]("admin")
    r = admin.post("/api/desk-phones", json={"mac": "80:5E:C0:12:34:56", "ext": "201", "model": "T46G"})
    assert r.status_code == 200 and r.json()["ok"]
    d = admin.get("/api/desk-phones").json()
    p = d["phones"][0]
    assert p["mac"] == MAC and p["ext"] == "201" and p["username"] == MAC and p["password"] and p["admin_password"]
    assert d["server_url"].endswith("/prov/yealink/") and "T46G" in d["models"]
    assert "last_fetch_ip" not in p
    cfg = admin.get(f"/api/desk-phones/{MAC}/config")
    assert cfg.status_code == 200 and "account.1.password = ********" in cfg.text and p["password"] not in cfg.text
    assert cfg.headers["cache-control"] == "no-store"
    assert admin.put(f"/api/desk-phones/{MAC}", json={"ext": "202", "model": "T46G"}).status_code == 200
    assert admin.get("/api/desk-phones").json()["phones"][0]["ext"] == "202"
    # one per extension
    r = admin.post("/api/desk-phones", json={"mac": "805ec0000001", "ext": "202"})
    assert r.status_code == 409 and "its own extension" in r.json()["detail"]
    # a new provisioning password
    assert admin.post(f"/api/desk-phones/{MAC}/new-password").status_code == 200
    assert admin.get("/api/desk-phones").json()["phones"][0]["password"] != p["password"]


def test_other_tenants_phones(world):
    op, acme = world["op"], world["acme"]
    assert op.post("/api/pbx/desk-phones", json={"mac": MAC, "ext": "203", "model": "T46G"}).status_code == 200
    admin = world["client"]("admin")
    assert admin.get("/api/desk-phones").json()["phones"] == []
    assert admin.get(f"/api/desk-phones/{MAC}/config").status_code == 404
    assert admin.delete(f"/api/desk-phones/{MAC}").status_code == 404
    r = admin.post("/api/desk-phones", json={"mac": MAC, "ext": "201"})
    assert r.status_code == 409 and "already" not in r.json()["detail"]


def test_bad_mac_never_reaches_a_path(world):
    admin = world["client"]("admin")
    assert admin.post("/api/desk-phones", json={"mac": "../extensions", "ext": "201"}).status_code == 400
    assert admin.get("/api/desk-phones/zz5ec0123456/config").status_code == 400


def test_remove_with_new_sip_password(world):
    acme = world["acme"]["id"]
    admin = world["client"]("admin")
    admin.post("/api/desk-phones", json={"mac": MAC, "ext": "201", "model": "T46G"})
    before = ext_row(world, acme, "201")["password"]
    assert admin.delete(f"/api/desk-phones/{MAC}?new_sip_password=true").status_code == 200
    assert admin.get("/api/desk-phones").json()["phones"] == []
    assert ext_row(world, acme, "201")["password"] != before
    # without it, the extension keeps its password
    admin.post("/api/desk-phones", json={"mac": MAC, "ext": "202", "model": "T46G"})
    before = ext_row(world, acme, "202")["password"]
    assert admin.delete(f"/api/desk-phones/{MAC}").status_code == 200
    assert ext_row(world, acme, "202")["password"] == before


def test_no_passwords_in_the_audit_log(world):
    admin = world["client"]("admin")
    admin.post("/api/desk-phones", json={"mac": MAC, "ext": "201", "model": "T46G"})
    p = admin.get("/api/desk-phones").json()["phones"][0]
    admin.post(f"/api/desk-phones/{MAC}/new-password")
    p2 = admin.get("/api/desk-phones").json()["phones"][0]
    from gwportal import db
    with db.connect() as conn:
        rows = [" ".join(str(v) for v in tuple(r)) for r in conn.execute("SELECT * FROM audit")]
    text = "\n".join(rows)
    assert "desk phone added" in text
    for secret in (p["password"], p["admin_password"], p2["password"]):
        assert secret not in text


def test_suspended_tenant_can_only_look(world):
    op, acme = world["op"], world["acme"]["id"]
    admin = world["client"]("admin")
    admin.post("/api/desk-phones", json={"mac": MAC, "ext": "201", "model": "T46G"})
    assert op.put(f"/api/pbx/tenants/{acme}", json={"name": "Acme", "status": "suspended"}).status_code == 200
    assert admin.get("/api/desk-phones").status_code == 200
    for method, path in (("POST", "/api/desk-phones"), ("PUT", f"/api/desk-phones/{MAC}"),
                         ("POST", f"/api/desk-phones/{MAC}/new-password"), ("DELETE", f"/api/desk-phones/{MAC}")):
        r = admin.request(method, path, json={"mac": "805ec0000001", "ext": "202"})
        assert r.status_code == 403 and "suspended" in r.json()["detail"], (method, path)


def test_rps_failure_details_stay_with_the_operator(world, monkeypatch):
    import httpx
    import rps

    def down(*a):
        raise httpx.ConnectError("no route")
    monkeypatch.setattr(rps, "ACCESS_KEY", "k")
    monkeypatch.setattr(rps, "ACCESS_SECRET", "s")
    monkeypatch.setattr(rps, "_send", down)
    monkeypatch.setattr(rps, "MESSAGES", {**rps.MESSAGES})
    admin = world["client"]("admin")
    r = admin.post("/api/desk-phones", json={"mac": MAC, "ext": "201", "model": "T54W"})
    assert r.status_code == 200 and r.json()["rps"] == "failed"
    d = admin.get("/api/desk-phones").json()
    assert d["rps"] and d["phones"][0]["rps_status"] == "failed"
    assert d["phones"][0]["rps_detail"] == "it couldn't be registered just now. Try again later."
    assert "unreachable" not in json.dumps(d) and "PBX_" not in json.dumps(d)
    assert admin.post(f"/api/desk-phones/{MAC}/rps").json() == {"ok": True, "registered": False}
    from gwportal import db
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE action = 'desk phone: Yealink RPS sync'").fetchone()[0] == 1


def test_desk_keys_staff_own_only_admins_any(world):
    """Staff choose the keys on their own extension's phone only; admins any of the tenant's; never another
    tenant's extension, as a key or as whose keys."""
    ann, admin = world["client"]("ann"), world["client"]("admin")
    v = ann.get("/api/desk-keys/201").json()
    assert v["keys"] == [] and [o["ext"] for o in v["options"]] == ["202"]  # clean; any other of its tenant's
    r = ann.put("/api/desk-keys/201", json={"keys": [{"position": 2, "target": "202"}]})
    assert r.status_code == 200 and [k["target"] for k in r.json()["keys"]] == ["202"]
    assert ann.get("/api/desk-keys/202").status_code == 404  # not hers
    assert ann.put("/api/desk-keys/202", json={"keys": []}).status_code == 404
    assert admin.put("/api/desk-keys/202", json={"keys": [{"position": 3, "target": "201"}]}).status_code == 200
    assert admin.get("/api/desk-keys/201").json()["keys"][0]["target"] == "202"
    # the main tenant's 203 isn't Acme's: not a key, and not whose keys
    assert admin.put("/api/desk-keys/201", json={"keys": [{"position": 2, "target": "203"}]}).status_code == 400
    assert admin.get("/api/desk-keys/203").status_code == 404


def test_desk_keys_extension_is_digits_only(world):
    admin = world["client"]("admin")
    for bad in ("..", "201x", "%2e%2e", "201%2F..%2Fdesk-phones"):
        assert admin.get(f"/api/desk-keys/{bad}").status_code == 404, bad
        assert admin.put(f"/api/desk-keys/{bad}", json={"keys": []}).status_code in (404, 405), bad


def test_staff_choose_a_ring_group_key(world):
    ann, admin = world["client"]("ann"), world["client"]("admin")
    r = admin.post("/api/groups", json={"name": "Reception", "members": ["202"]})
    assert r.status_code == 200, r.text
    number = next(g["number"] for g in admin.get("/api/routing").json()["ring_groups"] if g["name"] == "Reception")
    assert admin.post("/api/desk-phones", json={"mac": MAC, "ext": "201", "model": "T46G"}).status_code == 200
    v = ann.get("/api/desk-keys/201").json()
    assert {"number": number, "name": "Reception"} in v["groups"]
    r = ann.put("/api/desk-keys/201", json={"keys": [{"position": 2, "target": number, "kind": "group"}]})
    assert r.status_code == 200 and r.json()["keys"][0]["kind"] == "group"


def test_staff_speed_dials_and_send_to_own_phone(world, monkeypatch):
    import deskphones
    ann, admin = world["client"]("ann"), world["client"]("admin")
    assert admin.post("/api/desk-phones", json={"mac": MAC, "ext": "201", "model": "T46G"}).status_code == 200
    r = ann.put("/api/desk-keys/201", json={"keys": [{"position": 2, "target": "0871234567", "kind": "speed",
                                                      "label": "Mum"}]})
    assert r.status_code == 200, r.text
    assert r.json()["keys"][0]["name"] == "Mum" and r.json()["keys"][0]["kind"] == "speed"
    assert ann.put("/api/desk-keys/201", json={"keys": [{"position": 2, "target": "x1", "kind": "speed"}]}).status_code == 400
    sent = []
    monkeypatch.setattr(deskphones, "_sent_at", {})
    monkeypatch.setattr(deskphones, "desk_contact", lambda login: f"sip:{login}@203.0.113.5:5061")
    monkeypatch.setattr(deskphones, "on_a_call", lambda login: False)
    monkeypatch.setattr(deskphones, "asterisk_cli", lambda cmd, timeout=8: sent.append(cmd) or "Sending NOTIFY")
    assert ann.post("/api/desk-keys/202/send").status_code == 404 and not sent  # not hers
    r = ann.post("/api/desk-keys/201/send")
    assert r.status_code == 200 and len(sent) == 1, r.text
    assert "Sent" in r.json()["detail"]
    assert ann.post("/api/desk-keys/201/send").status_code == 400  # a moment ago: said so, not "unavailable"
