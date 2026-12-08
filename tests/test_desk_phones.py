"""Yealink desk phones: per-phone provisioning credentials bound to the
MAC, the phone's tenant's login and hostname, busy lamps for its own
tenant's extensions only."""
import base64
import re

import pytest
from fastapi.testclient import TestClient

from test_portal_caller import PORTAL, two  # noqa: F401  (main tenant 201-203 and Acme 201-202)

MAC, MAC2 = "805ec0123456", "805ec0abcdef"


def basic(user, pw):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


@pytest.fixture
def phones(two):
    main, pbx, op, portal, acme = two
    code = pbx.tenant_names(pbx.get_db(), acme).code
    acme_op = TestClient(main.app)
    acme_op.headers.update({"Authorization": "Bearer testtoken", "X-PBX-Tenant": str(acme)})
    acme_op.cookies.set("pbx_tenant", str(acme))  # the console's tenant switcher
    assert op.post("/api/pbx/desk-phones", json={"mac": "80:5E:C0:12:34:56", "ext": "201", "model": "T46G"}).status_code == 200
    assert acme_op.post("/api/pbx/desk-phones", json={"mac": MAC2, "ext": "202", "model": "T46G"}).status_code == 200
    pw = {r["mac"]: r["prov_pass"] for r in pbx.get_db().execute("SELECT mac, prov_pass FROM desk_phones")}
    return main, pbx, op, acme_op, acme, code, pw


def fetch(main, mac, creds=None):
    return TestClient(main.app).get(f"/prov/yealink/{mac}.cfg", headers=creds or {})


def test_challenge_then_config(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    r = fetch(main, MAC)
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    r = fetch(main, MAC, basic(MAC, pw[MAC]))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    cfg = r.text
    ext = dict(pbx.get_db().execute("SELECT * FROM extensions WHERE tenant_id = 1 AND ext = '201'").fetchone())
    assert "account.1.user_name = 201" in cfg and f"account.1.password = {ext['password']}" in cfg
    assert "account.1.sip_server.1.transport_type = 2" in cfg and "account.1.srtp_encryption = 2" in cfg
    # a clean phone: its own line only, every other key cleared
    assert "linekey.2.type = 0" in cfg and "linekey.2.value = \n" in cfg and "linekey.29.type = 0" in cfg
    # chosen keys: busy lamps, in their places
    assert op.put("/api/pbx/desk-keys/201", json={"keys": [{"position": 2, "target": "202"},
                                                           {"position": 4, "target": "203"}]}).status_code == 200
    cfg = fetch(main, MAC, basic(MAC, pw[MAC])).text
    assert "linekey.2.value = 202" in cfg and "linekey.3.type = 0" in cfg and "linekey.4.value = 203" in cfg
    # the code only: the phone adds the extension (it sent **20002000 with **2000 here)
    assert "linekey.2.pickup_value = **\n" in cfg and "features.pickup.direct_pickup_code = **" in cfg
    assert "features.config_dsskey_length = 1" in cfg  # long key labels
    assert "static.security.trust_certificates = 1" in cfg
    # every other account off, with no login or password (nothing set by hand stays signed in)
    assert "account.2.enable = 0" in cfg and "account.2.password = \n" in cfg and "account.16.enable = 0" in cfg
    assert "static.security.cn_validation = 1" in cfg


def test_tenant_phone(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    cfg = fetch(main, MAC2, basic(MAC2, pw[MAC2])).text
    assert f"account.1.user_name = {code}202" in cfg and f"account.1.auth_name = {code}202" in cfg
    assert "linekey.2.type = 0" in cfg  # clean until chosen
    assert acme_op.put("/api/pbx/desk-keys/202", json={"keys": [{"position": 2, "target": "201"}]}).status_code == 200
    cfg = fetch(main, MAC2, basic(MAC2, pw[MAC2])).text
    assert "linekey.2.value = 201" in cfg and "linekey.3.type = 0" in cfg  # Acme's 201, nothing of the main tenant's
    assert "203" not in cfg.split("account.1.password")[1].split("\n", 1)[1]


def test_credentials_bound_to_the_phone(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    assert fetch(main, MAC2, basic(MAC, pw[MAC])).status_code == 401  # one phone's credentials, another's file
    assert fetch(main, MAC, basic(MAC, "wrong")).status_code == 401
    assert fetch(main, MAC, basic(MAC2, pw[MAC2])).status_code == 401
    assert "refused" in open(pbx.CHANGES_LOG_PATH).read()
    assert fetch(main, "y000000000028").status_code == 404 and fetch(main, f"{MAC}-local").status_code == 404


def test_too_many_failures(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    import deskphones
    deskphones._failures.clear()
    for _ in range(deskphones.MAX_FAILURES):
        assert fetch(main, MAC, basic(MAC, "wrong")).status_code == 401
    assert fetch(main, MAC, basic(MAC, pw[MAC])).status_code == 429  # even the right ones, for a while
    deskphones._failures.clear()


def test_disabled_extension_logs_the_phone_out(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    assert op.put("/api/pbx/extensions/201", json={"name": "T1 201", "enabled": False}).status_code == 200
    cfg = fetch(main, MAC, basic(MAC, pw[MAC])).text
    assert "account.1.enable = 0" in cfg and "account.1.password = \n" in cfg  # blank: wiped from the phone too
    assert not re.search(r"account\.\d+\.password = \S", cfg)


def test_each_tenant_sees_its_own_phones(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    assert [p["mac"] for p in op.get("/api/pbx/desk-phones").json()["phones"]] == [MAC]
    assert [p["mac"] for p in acme_op.get("/api/pbx/desk-phones").json()["phones"]] == [MAC2]
    assert op.delete(f"/api/pbx/desk-phones/{MAC2}").status_code == 404
    assert op.get(f"/api/pbx/desk-phones/{MAC2}/config.cfg").status_code == 404
    assert acme_op.post("/api/pbx/desk-phones", json={"mac": MAC, "ext": "201"}).status_code == 409  # unique on the server
    assert acme_op.post("/api/pbx/desk-phones", json={"mac": "805ec0000001", "ext": "203"}).status_code == 400  # not Acme's


def test_checking_copy_hides_passwords(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    shown = op.get(f"/api/pbx/desk-phones/{MAC}/config.cfg").text
    assert "account.1.password = ********" in shown and "user_password = admin:********" in shown
    assert pw[MAC] not in shown


def test_portal_sees_only_its_tenants_phones(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    portal = TestClient(main.app)
    portal.headers.update({"X-Portal-Secret": PORTAL, "X-Portal-Tenant": code})
    r = portal.get("/api/pbx/desk-phones")
    assert r.status_code == 200 and [p["mac"] for p in r.json()["phones"]] == [MAC2]
    assert portal.get(f"/api/pbx/desk-phones/{MAC}/config.cfg").status_code == 404  # the main tenant's
    assert portal.delete(f"/api/pbx/desk-phones/{MAC}").status_code == 404


def test_one_phone_per_extension(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    r = op.post("/api/pbx/desk-phones", json={"mac": "805ec0000001", "ext": "201", "model": "T46G"})
    assert r.status_code == 409 and "already on extension 201" in r.json()["detail"]
    assert op.post("/api/pbx/desk-phones", json={"mac": "805ec0000001", "ext": "202", "model": "T46G"}).status_code == 200
    assert op.put("/api/pbx/desk-phones/805ec0000001", json={"ext": "201", "model": "T46G"}).status_code == 409
    assert op.put(f"/api/pbx/desk-phones/{MAC}", json={"ext": "201", "model": "T41P"}).status_code == 200  # itself


def test_server_url_for_desk_phones(phones, monkeypatch):
    main, pbx, op, acme_op, acme, code, pw = phones
    import deskphones
    assert op.get("/api/pbx/desk-phones").json()["server_url"] == "https://pbx.example/prov/yealink/"  # falls back
    monkeypatch.setattr(deskphones, "DESKPHONE_BASE_URL", "https://pbx.other.example")
    d = op.get("/api/pbx/desk-phones").json()
    assert d["server_url"] == "https://pbx.other.example/prov/yealink/" and d["ready"]


def test_another_tenants_mac_is_not_revealed(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    r = acme_op.post("/api/pbx/desk-phones", json={"mac": MAC, "ext": "201", "model": "T46G"})
    assert r.status_code == 409 and "already" not in r.json()["detail"] and "support" in r.json()["detail"]
    r = op.post("/api/pbx/desk-phones", json={"mac": MAC, "ext": "203", "model": "T46G"})
    assert r.status_code == 409 and "already added" in r.json()["detail"]


def test_failure_table_forgets_expired_ips(phones, monkeypatch):
    main, pbx, op, acme_op, acme, code, pw = phones
    import deskphones
    deskphones._failures.clear()
    fetch(main, MAC, basic(MAC, "wrong"))
    assert len(deskphones._failures) == 1
    fetch(main, MAC, basic(MAC, pw[MAC]))  # a good fetch adds nothing
    assert len(deskphones._failures) == 1
    monkeypatch.setattr(deskphones, "FAILURE_WINDOW", -1)  # everything has expired
    assert fetch(main, MAC, basic(MAC, pw[MAC])).status_code == 200
    assert deskphones._failures == {}


def test_tenant_hostname_for_provisioning(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    host = "acme.sip.example.ie"
    assert op.put(f"/api/pbx/tenants/{acme}", json={"name": "Acme", "status": "active", "sip_host": host}).status_code == 200
    assert acme_op.get("/api/pbx/desk-phones").json()["server_url"] == f"https://{host}/prov/yealink/"
    assert op.get("/api/pbx/desk-phones").json()["server_url"] == "https://pbx.example/prov/yealink/"  # no hostname
    c = TestClient(main.app)
    # its own hostname, or the shared one: served
    assert c.get(f"/prov/yealink/{MAC2}.cfg", headers={**basic(MAC2, pw[MAC2]), "Host": host}).status_code == 200
    assert c.get(f"/prov/yealink/{MAC2}.cfg", headers={**basic(MAC2, pw[MAC2]), "Host": "pbx.example"}).status_code == 200
    # the main tenant's phone under Acme's hostname: refused
    assert c.get(f"/prov/yealink/{MAC}.cfg", headers={**basic(MAC, pw[MAC]), "Host": host}).status_code == 401


def test_chosen_keys_rules(phones):
    """Any of the tenant's extensions, never its own or another tenant's; kept with the extension (a new phone
    keeps them); a switched-off one leaves its key blank but keeps its place; deleting the extension clears them."""
    main, pbx, op, acme_op, acme, code, pw = phones

    def put(client, ext, keys):
        return client.put(f"/api/pbx/desk-keys/{ext}", json={"keys": [{"position": p, "target": t} for p, t in keys]})
    assert put(op, "201", [(2, "201")]).status_code == 400  # its own line is key 1
    assert put(op, "201", [(2, "999")]).status_code == 400  # no such extension
    assert put(op, "201", [(1, "202")]).status_code == 400 and put(op, "201", [(30, "202")]).status_code == 400
    assert put(op, "201", [(2, "202"), (2, "203")]).status_code == 400
    assert put(acme_op, "202", [(2, "203")]).status_code == 400  # the main tenant's 203: not Acme's
    assert acme_op.get("/api/pbx/desk-keys/203").status_code == 404
    assert put(op, "201", [(2, "202"), (3, "203")]).status_code == 200
    assert acme_op.get("/api/pbx/desk-keys/201").json()["keys"] == []  # Acme's 201 is its own
    view = op.get("/api/pbx/desk-keys/201").json()
    assert view["model"] == "T46G" and view["keys_available"] == 26 and [k["target"] for k in view["keys"]] == ["202", "203"]
    # switched off: blank on the phone, still in its place
    with pbx.get_db() as conn:
        conn.execute("UPDATE extensions SET enabled = 0 WHERE tenant_id = 1 AND ext = '202'")
        conn.commit()
    cfg = fetch(main, MAC, basic(MAC, pw[MAC])).text
    assert "linekey.2.type = 0" in cfg and "linekey.3.value = 203" in cfg
    keys = op.get("/api/pbx/desk-keys/201").json()["keys"]
    assert keys[0]["target"] == "202" and keys[0]["active"] is False
    assert put(op, "201", [(2, "202"), (3, "203")]).status_code == 200  # saving again keeps it
    # a new phone (another model) on the extension keeps them; a T31P only shows what fits
    assert op.delete(f"/api/pbx/desk-phones/{MAC}").status_code == 200
    assert op.post("/api/pbx/desk-phones", json={"mac": MAC, "ext": "201", "model": "T31P"}).status_code == 200
    new_pw = pbx.get_db().execute("SELECT prov_pass FROM desk_phones WHERE mac = ?", (MAC,)).fetchone()[0]
    with pbx.get_db() as conn:
        conn.execute("UPDATE extensions SET enabled = 1 WHERE tenant_id = 1 AND ext = '202'")
        conn.commit()
    cfg = fetch(main, MAC, basic(MAC, new_pw)).text
    assert "linekey.2.value = 202" in cfg and "linekey.3.type = 0" in cfg  # a T31P has 2 keys
    assert op.get("/api/pbx/desk-keys/201").json()["keys_available"] == 1
    # deleting the extension clears its own keys
    assert op.post("/api/pbx/extensions", json={"ext": "299", "name": "Temp"}).status_code == 200
    assert put(op, "299", [(2, "202")]).status_code == 200
    assert op.delete("/api/pbx/extensions/299").status_code == 200
    assert pbx.get_db().execute("SELECT COUNT(*) FROM desk_keys WHERE tenant_id = 1 AND ext = '299'").fetchone()[0] == 0


def test_no_web_user_login(phones):
    """The Yealink's web "user" login (user/user from the factory) gets a long password nobody is shown: before
    the admin's (one setting, two lines), stable, new with a new provisioning password, hidden in the preview."""
    main, pbx, op, acme_op, acme, code, pw = phones
    cfg = fetch(main, MAC, basic(MAC, pw[MAC])).text
    lines = [ln for ln in cfg.splitlines() if ln.startswith("static.security.user_password = ")]
    assert [ln.split(" = ")[1].split(":")[0] for ln in lines] == ["user", "admin"]
    user = lines[0].split(":", 1)[1]
    assert len(user) >= 20 and user != "user" and "," not in user and ":" not in user
    assert user == fetch(main, MAC, basic(MAC, pw[MAC])).text.split("user_password = user:")[1].split("\n")[0]
    row = {r["mac"]: r for r in op.get("/api/pbx/desk-phones").json()["phones"]}[MAC]
    assert user not in str(row)
    preview = op.get(f"/api/pbx/desk-phones/{MAC}/config.cfg").text
    assert user not in preview and "user_password = user:********" in preview
    op.post(f"/api/pbx/desk-phones/{MAC}/new-password")
    new = pbx.get_db().execute("SELECT prov_pass FROM desk_phones WHERE mac = ?", (MAC,)).fetchone()[0]
    assert user not in fetch(main, MAC, basic(MAC, new)).text


def test_ring_group_keys(phones):
    """A ring group key: a busy lamp for the group's number (its calls), answered with **<number>; only the
    tenant's own ring groups (not a menu, not another tenant's); a deleted group leaves its key blank in place.
    The dialplan marks each group's call with its tenant, and each tenant gets only its own hints and pickups."""
    main, pbx, op, acme_op, acme, code, pw = phones
    assert op.post("/api/pbx/ringgroups", json={"number": "650", "name": "Sales", "members": ["202", "203"]}).status_code == 200
    menu = op.post("/api/pbx/ivr", json={"name": "Menu", "options": {"1": "202"}})
    assert menu.status_code == 200
    menu = menu.json()["number"]
    assert acme_op.post("/api/pbx/ringgroups", json={"number": "651", "name": "Acme team", "members": ["201"]}).status_code == 200

    def put(client, ext, keys):
        return client.put(f"/api/pbx/desk-keys/{ext}",
                          json={"keys": [{"position": p, "target": t, "kind": k} for p, t, k in keys]})
    assert put(op, "201", [(2, menu, "group")]).status_code == 400  # a menu isn't a ring group
    assert put(op, "201", [(2, "651", "group")]).status_code == 400  # Acme's
    assert put(op, "201", [(2, "650", "nonsense")]).status_code == 400
    r = put(op, "201", [(2, "650", "group"), (3, "202", "blf")])
    assert r.status_code == 200 and {"number": "650", "name": "Sales"} in r.json()["groups"]
    assert r.json()["keys"][0] == {"position": 2, "kind": "group", "target": "650", "name": "Sales", "site": "",
                                   "label": "650 Sales", "active": True}
    cfg = fetch(main, MAC, basic(MAC, pw[MAC])).text
    assert "linekey.2.type = 16" in cfg and "linekey.2.value = 650" in cfg and "linekey.2.label = 650 Sales" in cfg
    assert "linekey.2.pickup_value = **\n" in cfg and "linekey.3.value = 202" in cfg
    # the dialplan: its lamp and **650 for the main tenant only; Acme's 651 under Acme's own mark
    with pbx.get_db() as conn:
        plan = pbx.build_portal_dialplan(conn)
        main_t, acme_t = pbx.tenant_names(conn, 1), pbx.tenant_names(conn, acme)
    mark, acme_mark = pbx.rg_mark(main_t, "650"), pbx.rg_mark(acme_t, "651")
    assert mark != pbx.rg_mark(acme_t, "650")
    main_hints = plan.split(f"[{main_t.hints}]")[1].split("\n[")[0]
    acme_hints = plan.split(f"[{acme_t.hints}]")[1].split("\n[")[0]
    assert f"exten => 650,hint,Custom:{mark}" in main_hints and "651" not in main_hints
    assert f"exten => 651,hint,Custom:{acme_mark}" in acme_hints and "650,hint" not in acme_hints
    main_features = plan.split(f"[{main_t.features}]")[1].split("\n[")[0]
    acme_features = plan.split(f"[{acme_t.features}]")[1].split("\n[")[0]
    assert f"exten => **650,1,Pickup({mark}@PICKUPMARK)" in main_features and "**651" not in main_features
    assert f"exten => **651,1,Pickup({acme_mark}@PICKUPMARK)" in acme_features and "**650" not in acme_features
    group = plan.split("exten => 650,1,NoOp(Ring group 650")[1].split("exten =>")[0]
    assert f"Set(__PICKUPMARK={mark})" in group and f"Set(__RGMARK={mark})" in group
    assert f"{pbx.REC_DIAL}{pbx.RG_DIAL}" in group
    assert group.index("Set(__PICKUPMARK=)") > group.index("Dial(")  # cleared once nobody answered
    from test_ceilings import jumps_bad
    assert not jumps_bad(plan)
    # a deleted group: blank, in its place
    assert op.delete("/api/pbx/ringgroups/650").status_code == 200
    keys = op.get("/api/pbx/desk-keys/201").json()["keys"]
    assert keys[0]["target"] == "650" and keys[0]["active"] is False
    cfg = fetch(main, MAC, basic(MAC, pw[MAC])).text
    assert "linekey.2.type = 0" in cfg and "linekey.3.value = 202" in cfg
    assert put(op, "201", [(2, "650", "group"), (3, "202", "blf")]).status_code == 200  # kept where it was


def test_short_labels_on_small_screens(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    import deskphones
    assert deskphones.short_label("201", "Mary Smith") == "201 Mary" and deskphones.short_label("650", "") == "650"
    db = pbx.get_db()
    db.execute("UPDATE extensions SET name = 'Mary Smith' WHERE tenant_id = 1 AND ext = '202'")
    db.commit()
    assert op.put("/api/pbx/desk-keys/201", json={"keys": [{"position": 2, "target": "202"}]}).status_code == 200
    assert "linekey.2.label = 202 Mary Smith\n" in fetch(main, MAC, basic(MAC, pw[MAC])).text  # T46G: in full
    assert op.put(f"/api/pbx/desk-phones/{MAC}", json={"ext": "201", "model": "T41P"}).status_code == 200
    assert "linekey.2.label = 202 Mary\n" in fetch(main, MAC, basic(MAC, pw[MAC])).text  # T41P: number, first name


def test_speed_dial_keys(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    keys = [{"position": 2, "target": "0871234567", "kind": "speed", "label": "Head office"},
            # a label can't add a line to the phone's file, nor a ; or = to a Cisco's key
            {"position": 3, "target": "+353 1 234 5678".replace(" ", ""), "kind": "speed",
             "label": "Evil\nstatic.security.user_password = admin:x"},
            {"position": 4, "target": "*97", "kind": "speed"}]
    r = op.put("/api/pbx/desk-keys/201", json={"keys": keys})
    assert r.status_code == 200, r.text
    got = {k["position"]: k for k in r.json()["keys"]}
    assert got[2]["name"] == "Head office" and got[4]["label"] == "*97"  # no label: the number
    cfg = fetch(main, MAC, basic(MAC, pw[MAC])).text
    assert "linekey.2.type = 13\n" in cfg and "linekey.2.value = 0871234567\n" in cfg
    assert "linekey.2.label = Head office\n" in cfg and "linekey.3.value = +35312345678\n" in cfg
    assert cfg.count("static.security.user_password = admin:") == 1
    assert re.search(r"^linekey\.3\.label = Evil static\.security$", cfg, re.M)  # one line, 20 at most
    for bad in ("12a", "1", "0871234567;x", "1" * 21, "087 123", "+"):
        r = op.put("/api/pbx/desk-keys/201", json={"keys": [{"position": 2, "target": bad, "kind": "speed"}]})
        assert r.status_code == 400, bad
    # short-label models keep the label as given
    assert op.put(f"/api/pbx/desk-phones/{MAC}", json={"ext": "201", "model": "T41P"}).status_code == 200
    assert "linekey.2.label = Head office\n" in fetch(main, MAC, basic(MAC, pw[MAC])).text


def registrar(login, ua="Yealink SIP-T46G 28.83.0.120", uri=None):
    uri = uri or f"sip:{login}@203.0.113.5:40512;transport=tls;x-ast-orig-host=192.168.178.30:5061"
    return f'/registrar/contact/{login};@abc123: {{"uri":"{uri}","user_agent":"{ua}","expiration_time":"0"}}\n'


def test_send_to_phone_now(phones, monkeypatch):
    main, pbx, op, acme_op, acme, code, pw = phones
    import deskphones
    state = {"reg": "", "channels": "", "notify": "Sending NOTIFY of type 'gw-yealink-sync' to 'x'"}
    sent = []

    def cli(cmd, timeout=8):
        if cmd.startswith("database show registrar"):
            return state["reg"]
        if cmd.startswith("core show channels"):
            return state["channels"]
        if cmd.startswith("pjsip send notify"):
            sent.append(cmd)
            return state["notify"]
        return ""
    monkeypatch.setattr(deskphones, "asterisk_cli", cli)
    monkeypatch.setattr(deskphones, "_sent_at", {})
    assert op.post("/api/pbx/desk-keys/203/send").status_code == 404  # no phone there
    r = op.post("/api/pbx/desk-keys/201/send")
    assert r.status_code == 400 and "isn't connected" in r.json()["detail"] and not sent
    # the extension's app only: never sent to it
    state["reg"] = registrar("201", ua="Groundwire/6.4", uri="sip:201@198.51.100.9:5060")
    assert op.post("/api/pbx/desk-keys/201/send").status_code == 400 and not sent
    # a contact that could break the command: never used
    state["reg"] = registrar("201", uri="sip:201@1.2.3.4 core restart now")
    assert op.post("/api/pbx/desk-keys/201/send").status_code == 400 and not sent
    state["reg"] = registrar("201") + registrar("2019")  # and another extension's, never mixed up
    state["channels"] = "PJSIP/201-0000002a!from-internal!...\n"
    assert "on a call" in op.post("/api/pbx/desk-keys/201/send").json()["detail"] and not sent
    state["channels"] = "PJSIP/2019-0000002b!from-internal!...\n"
    r = op.post("/api/pbx/desk-keys/201/send")
    assert r.status_code == 200, r.text
    assert sent == ["pjsip send notify gw-yealink-sync uri "
                    "sip:201@203.0.113.5:40512;transport=tls;x-ast-orig-host=192.168.178.30:5061"]
    assert op.post("/api/pbx/desk-keys/201/send").status_code == 400 and len(sent) == 1  # once in a while
    # another tenant's: its own phone only, under its own login
    login = pbx.tenant_names(pbx.get_db(), acme).login("202")
    state["reg"], state["channels"] = registrar(login), ""
    assert acme_op.post("/api/pbx/desk-keys/202/send").status_code == 200 and login in sent[-1]
    # the server not set up for it yet
    monkeypatch.setattr(deskphones, "_sent_at", {})
    state["reg"], state["notify"] = registrar("201"), "Unable to find notify type 'gw-yealink-sync'"
    assert "isn't set up" in op.post("/api/pbx/desk-keys/201/send").json()["detail"]


def test_phone_settings_for_sending(phones):
    main, pbx, op, acme_op, acme, code, pw = phones
    assert "sip.notify_reboot_enable = 0\n" in fetch(main, MAC, basic(MAC, pw[MAC])).text
