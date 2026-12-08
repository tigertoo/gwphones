"""Cisco desk phones (6800 series, Multiplatform firmware): <mac>.xml behind that phone's own credentials, the
settings names checked on a CP-6861, names that can't break the XML, never Yealink RPS."""
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from test_desk_phones import basic
from test_portal_caller import PORTAL, two  # noqa: F401

CISCO, CISCO2, YEALINK = "345da871ceea", "345da871ceeb", "805ec0123456"


@pytest.fixture
def cisco(two, monkeypatch):
    main, pbx, op, portal, acme = two
    import deskphones
    import rps
    calls = []
    monkeypatch.setattr(rps, "ready", lambda: True)
    monkeypatch.setattr(rps, "register", lambda *a, **k: calls.append(a) or "rps-1")
    acme_op = TestClient(main.app)
    acme_op.headers.update({"Authorization": "Bearer testtoken", "X-PBX-Tenant": str(acme)})
    acme_op.cookies.set("pbx_tenant", str(acme))
    r = op.post("/api/pbx/desk-phones", json={"mac": "34:5D:A8:71:CE:EA", "ext": "201", "model": "CP-6861"})
    assert r.status_code == 200 and "Profile Rule" in r.json()["message"]
    assert acme_op.post("/api/pbx/desk-phones", json={"mac": CISCO2, "ext": "202", "model": "CP-6861"}).status_code == 200
    assert op.post("/api/pbx/desk-phones", json={"mac": YEALINK, "ext": "202", "model": "T46G"}).status_code == 200
    pw = {r["mac"]: r["prov_pass"] for r in pbx.get_db().execute("SELECT mac, prov_pass FROM desk_phones")}
    return main, pbx, op, acme_op, acme, pw, calls, deskphones


def fetch(main, path, creds=None):
    return TestClient(main.app).get(path, headers=creds or {})


def profile(text):
    root = ET.fromstring(text)
    assert root.tag == "flat-profile"
    return {e.tag: (e.text or "") for e in root}


def test_challenge_then_profile(cisco):
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    assert fetch(main, f"/prov/cisco/{CISCO}.xml").status_code == 401
    r = fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO]))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/xml")
    p = profile(r.text)
    ext = pbx.get_db().execute("SELECT * FROM extensions WHERE tenant_id = 1 AND ext = '201'").fetchone()
    assert p["User_ID_1_"] == "201" and p["Auth_ID_1_"] == "201" and p["Password_1_"] == ext["password"]
    assert p["SIP_Transport_1_"] == "TLS" and p["Secure_Call_Option_1_"] == "Required" and p["Register_1_"] == "Yes"
    assert p["Secure_Call_Setting"] == "Yes" and p["Secure_Call_Serv"] == "Yes"
    assert p["Customizable_PLK_Options"] == "sd;blf;cp;"  # busy lamps allowed on line keys
    assert p["Profile_Rule"] == f"[--uid {CISCO} --pwd {pw[CISCO]}]" + deskphones.server_url(1, "cisco") + f"{CISCO}.xml"
    assert p["Time_Zone"] == "GMT" and p["Voice_Mail_Number"] == "*97"
    # the phone's own forwarding / DND codes cleared (the server does them), pickup as gwphones'
    assert p["Cfwd_All_Act_Code"] == "" and p["DND_Act_Code"] == "" and p["Call_Pickup_Code"] == "**"
    assert p["Group_Call_Pickup_Code"] == "*8"
    # a clean phone: its own line only
    assert all(p[f"Extended_Function_{n}_"] == "" and p[f"Short_Name_{n}_"] == "" for n in (2, 3, 4))
    # chosen keys, in their places; one beyond the 6861's 4 keys is kept but not sent
    assert op.put("/api/pbx/desk-keys/201", json={"keys": [{"position": 2, "target": "202"}, {"position": 3, "target": "203"},
                                                           {"position": 6, "target": "202"}]}).status_code == 200
    p = profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO])).text)
    assert p["Extended_Function_2_"].startswith("fnc=blf+sd+cp;sub=202@$PROXY;usr=202@$PROXY;nme=202 ")
    assert "sub=203@$PROXY" in p["Extended_Function_3_"]
    assert p["Extension_2_"] == "Disabled" and p["Extended_Function_4_"] == ""
    assert "Extended_Function_5_" not in p and "Extended_Function_6_" not in p
    assert op.get("/api/pbx/desk-keys/201").json()["keys_available"] == 3
    assert p["Line_Enable_2_"] == "No"


def test_each_make_its_own_file_and_its_own_credentials(cisco):
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    assert fetch(main, f"/prov/yealink/{CISCO}.cfg", basic(CISCO, pw[CISCO])).status_code == 404
    assert fetch(main, f"/prov/cisco/{YEALINK}.xml", basic(YEALINK, pw[YEALINK])).status_code == 404
    assert fetch(main, f"/prov/cisco/{CISCO2}.xml", basic(CISCO, pw[CISCO])).status_code == 401
    assert fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, "wrong")).status_code == 401
    deskphones._failures.clear()


def test_tenant_phone_and_names_that_could_break_xml(cisco):
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    assert acme_op.put("/api/pbx/desk-keys/202", json={"keys": [{"position": 2, "target": "201"}]}).status_code == 200
    with pbx.get_db() as conn:
        conn.execute("UPDATE extensions SET name = ? WHERE tenant_id = ? AND ext = '201'", ("O'Brien & <Sons>; a=b", acme))
        conn.execute("UPDATE extensions SET name = ? WHERE tenant_id = ? AND ext = '202'", ('Mary "Desk" & Co', acme))
        conn.commit()
    p = profile(fetch(main, f"/prov/cisco/{CISCO2}.xml", basic(CISCO2, pw[CISCO2])).text)  # still well-formed XML
    code = pbx.tenant_names(pbx.get_db(), acme).code
    assert p["User_ID_1_"] == f"{code}202" and p["Display_Name_1_"] == 'Mary "Desk" & Co'
    assert p["Short_Name_2_"].startswith("201 O'Brien & <Sons>") and ";" not in p["Short_Name_2_"]
    assert "sub=201@$PROXY" in p["Extended_Function_2_"] and "203" not in p["Extended_Function_3_"]


def test_never_yealink_rps_and_the_dashboard(cisco):
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    assert [c[0] for c in calls] == [YEALINK]  # only the Yealink went to RPS
    rows = {r["mac"]: r for r in op.get("/api/pbx/desk-phones").json()["phones"]}
    c = rows[CISCO]
    assert c["make"] == "cisco" and c["profile_rule"].startswith(f"[--uid {CISCO} --pwd ")
    assert deskphones._cisco_password_ok(c["admin_password"])  # gwphones' own, shown
    assert rows[YEALINK]["make"] == "yealink" and rows[YEALINK]["profile_rule"] == ""
    assert "CP-6861" in op.get("/api/pbx/desk-phones").json()["models"]
    assert op.post(f"/api/pbx/desk-phones/{CISCO}/rps").status_code == 400
    msg = op.post(f"/api/pbx/desk-phones/{CISCO}/new-password").json()["message"]
    assert "Profile Rule" in msg and [c[0] for c in calls] == [YEALINK]
    # it records what it runs, from its user agent
    fetch(main, f"/prov/cisco/{CISCO}.xml", {**basic(CISCO, pbx.get_db().execute(
        "SELECT prov_pass FROM desk_phones WHERE mac = ?", (CISCO,)).fetchone()[0]),
        "User-Agent": f"Cisco-CP-6861-3PCC/12.0.7 ({CISCO})"})
    assert {r["mac"]: r for r in op.get("/api/pbx/desk-phones").json()["phones"]}[CISCO]["firmware"] == "12.0.7"
    # the preview hides the passwords
    preview = op.get(f"/api/pbx/desk-phones/{CISCO}/config.cfg").text
    assert "<Password_1_>********</Password_1_>" in preview and "--pwd ********]" in preview


def test_extension_off_logs_it_out(cisco):
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    with pbx.get_db() as conn:
        conn.execute("UPDATE extensions SET enabled = 0 WHERE tenant_id = 1 AND ext = '201'")
        conn.commit()
    p = profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO])).text)
    assert p["Register_1_"] == "No" and p["Password_1_"] == "" and p["Line_Enable_1_"] == "No"


def test_admin_password(cisco):
    """gwphones' own admin password, one the Cisco's rules accept; shown in the console, hidden in the preview."""
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    with pbx.get_db() as conn:  # a Cisco added before: a Yealink-style password
        conn.execute("UPDATE desk_phones SET admin_pass = 'weakpass' WHERE mac = ?", (CISCO,))
        conn.commit()
    p = profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO])).text)
    stored = pbx.get_db().execute("SELECT admin_pass FROM desk_phones WHERE mac = ?", (CISCO,)).fetchone()[0]
    assert stored != "weakpass" and deskphones._cisco_password_ok(stored) and p["Admin_Password"] == stored
    row = {r["mac"]: r for r in op.get("/api/pbx/desk-phones").json()["phones"]}[CISCO]
    assert row["admin_password"] == stored
    assert "<Admin_Password>********</Admin_Password>" in op.get(f"/api/pbx/desk-phones/{CISCO}/config.cfg").text
    for _ in range(50):  # always upper, lower, digit and symbol
        assert deskphones._cisco_password_ok(deskphones.cisco_admin_password())
    # a new Cisco gets one straight away; a Yealink keeps its own kind
    r = op.post("/api/pbx/desk-phones", json={"mac": "345da871cee1", "ext": "203", "model": "CP-6851"})
    assert r.status_code == 200
    assert deskphones._cisco_password_ok(pbx.get_db().execute(
        "SELECT admin_pass FROM desk_phones WHERE mac = '345da871cee1'").fetchone()[0])


def test_company_directory(cisco, monkeypatch):
    """The Cisco's XML Directory Service: gwphones' books with the phone's own login, paged, names escaped."""
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    import directory
    p = profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO])).text)
    assert p["XML_Directory_Service_URL"] == deskphones.server_url(1, "cisco") + "directory/"
    assert p["XML_User_Name"] == CISCO and p["XML_Password"] == pw[CISCO]
    assert "<XML_Password>********</XML_Password>" in op.get(f"/api/pbx/desk-phones/{CISCO}/config.cfg").text
    # only with the phone's own credentials
    assert fetch(main, "/prov/cisco/directory/").status_code == 401
    assert fetch(main, "/prov/cisco/directory/", basic(CISCO, "wrong")).status_code == 401
    deskphones._failures.clear()
    with pbx.get_db() as conn:
        conn.execute("UPDATE extensions SET name = ? WHERE tenant_id = 1 AND ext = '202'", ("O'Brien & <Sons>",))
        conn.execute("INSERT INTO directory_extras (tenant_id, ext, mobile, ddi, department) VALUES (1, '202', "
                     "'0871234567', '061123456', 'Sales')")
        conn.commit()
    r = fetch(main, "/prov/cisco/directory/", basic(CISCO, pw[CISCO]))
    root = ET.fromstring(r.text)  # well-formed, whatever the names
    assert r.status_code == 200 and root.tag == "CiscoIPPhoneDirectory"  # one book: straight to it
    entries = [(e.findtext("Name"), e.findtext("Telephone")) for e in root.findall("DirectoryEntry")]
    assert ("O'Brien & <Sons> - Sales", "202") in entries and ("O'Brien & <Sons> (mobile)", "0871234567") in entries
    assert ("O'Brien & <Sons> (direct)", "061123456") in entries
    assert all(t != "201" or n for n, t in entries) and not any("Acme" in n for n, t in entries)
    keys = [k.findtext("Name") for k in root.findall("SoftKeyItem")]
    assert keys == ["Dial", "Exit"]  # one page
    # the other tenant's Cisco sees only its own tenant
    acme_dir = ET.fromstring(fetch(main, "/prov/cisco/directory/", basic(CISCO2, pw[CISCO2])).text)
    assert "O'Brien" not in ET.tostring(acme_dir, encoding="unicode")
    # paging: two a page here
    monkeypatch.setattr(directory, "CISCO_PAGE", 2)
    first = ET.fromstring(fetch(main, "/prov/cisco/directory/1", basic(CISCO, pw[CISCO])).text)
    assert len(first.findall("DirectoryEntry")) == 2 and first.findtext("Title").endswith("(1/3)")
    nxt = {k.findtext("Name"): k.findtext("URL") for k in first.findall("SoftKeyItem")}
    assert nxt["Next"].endswith("/prov/cisco/directory/1?page=2") and "Previous" not in nxt
    second = ET.fromstring(fetch(main, "/prov/cisco/directory/1?page=2", basic(CISCO, pw[CISCO])).text)
    keys = {k.findtext("Name"): k.findtext("URL") for k in second.findall("SoftKeyItem")}
    assert keys["Previous"].endswith("?page=1") and keys["Next"].endswith("?page=3")
    assert fetch(main, "/prov/cisco/directory/9", basic(CISCO, pw[CISCO])).status_code == 404


def test_no_web_user_login(cisco):
    """The web "user" login gets a long password nobody is shown: stable between fetches, new with a new
    provisioning password, within the firmware's rules; the prompt for one is off; hidden in the preview."""
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    first = profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO])).text)
    again = profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO])).text)
    assert first["User_Password"] == again["User_Password"] and first["User_Password_Prompt"] == "No"
    # the screen's menus: only the Profile Rule asks for it; factory reset is open for troubleshooting
    assert first["Require_Authentication_for_LCD_Menu_Access"] == "Customized"
    assert first["Factory_Reset_Menu"] == "No" and first["Profile_Rule_Menu"] == "Yes"
    user = first["User_Password"]
    assert deskphones._cisco_password_ok(user) and len(user) >= 20 and user != first["Admin_Password"]
    row = {r["mac"]: r for r in op.get("/api/pbx/desk-phones").json()["phones"]}[CISCO]
    assert user not in str(row)  # never shown
    assert "<User_Password>********</User_Password>" in op.get(f"/api/pbx/desk-phones/{CISCO}/config.cfg").text
    op.post(f"/api/pbx/desk-phones/{CISCO}/new-password")
    new = pbx.get_db().execute("SELECT prov_pass FROM desk_phones WHERE mac = ?", (CISCO,)).fetchone()[0]
    assert profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, new)).text)["User_Password"] != user


def test_ring_group_key_on_a_cisco(cisco):
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    assert op.post("/api/pbx/ringgroups", json={"number": "650", "name": "Sales team", "members": ["202"]}).status_code == 200
    assert op.put("/api/pbx/desk-keys/201", json={"keys": [{"position": 2, "target": "650", "kind": "group"}]}).status_code == 200
    p = profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO])).text)
    assert p["Extended_Function_2_"] == "fnc=blf+sd+cp;sub=650@$PROXY;usr=650@$PROXY;nme=650 Sales team"
    assert p["Short_Name_2_"] == "650 Sales team"


def test_speed_dial_and_sending_on_a_cisco(cisco, monkeypatch):
    main, pbx, op, acme_op, acme, pw, calls, deskphones = cisco
    keys = [{"position": 2, "target": "0871234567", "kind": "speed", "label": "Head; office=1"}]
    assert op.put("/api/pbx/desk-keys/201", json={"keys": keys}).status_code == 200
    p = profile(fetch(main, f"/prov/cisco/{CISCO}.xml", basic(CISCO, pw[CISCO])).text)
    assert p["Extended_Function_2_"] == "fnc=sd;ext=0871234567@$PROXY;nme=Head office 1"
    assert p["Short_Name_2_"] == "Head office 1"
    assert p["Resync_From_SIP"] == "Yes" and p["Auth_Resync-Reboot_1_"] == "No"
    sent = []
    reg = ('/registrar/contact/201;@ff01: {"uri":"sip:201@203.0.113.5:40999;transport=tls",'
           '"user_agent":"Cisco-CP-6861-3PCC/12.0.7_MPP","expiration_time":"0"}\n')
    monkeypatch.setattr(deskphones, "asterisk_cli", lambda cmd, timeout=8: (
        reg if cmd.startswith("database") else "" if cmd.startswith("core") else sent.append(cmd) or "Sending NOTIFY"))
    monkeypatch.setattr(deskphones, "_sent_at", {})
    assert op.post("/api/pbx/desk-keys/201/send").status_code == 200
    assert sent == ["pjsip send notify gw-cisco-resync uri sip:201@203.0.113.5:40999;transport=tls"]
