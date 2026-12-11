"""Opening hours on IVR menus (hours.py, pbx.hours_state / hours_lines), and moving the
schedules of before (business_hours, 4XX) onto them."""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

DUBLIN = ZoneInfo("Europe/Dublin")


@pytest.fixture
def h(env):
    import main, pbx
    op = TestClient(main.app)
    op.headers.update({"Authorization": "Bearer testtoken", "X-PBX-Tenant": "1"})
    for e in ("201", "202", "203"):
        assert op.post("/api/pbx/extensions", json={"ext": e, "name": f"Person {e}"}).status_code == 200
    assert op.post("/api/pbx/ringgroups", json={"name": "Office", "members": ["201", "202"]}).status_code == 200
    assert op.post("/api/pbx/ringgroups", json={"name": "Night", "members": ["203"]}).status_code == 200
    assert op.post("/api/pbx/ivr", json={"name": "Main", "options": {"1": "600"}}).status_code == 200
    return main, pbx, op


CHRISTMAS = [{"name": "Christmas", "start": "2099-12-24", "end": "2100-01-02", "closed_target": "601"},
             {"name": "Christmas Eve", "start": "2099-12-24", "end": "2099-12-24", "hours": [["09:00", "13:00"]]}]
WEEK = {d: [["09:00", "17:30"]] for d in ("mon", "tue", "wed", "thu", "fri")}


def set_hours(op, kind, number, **hours):
    body = {"on": True, "week": WEEK, "closed_target": "vm:201", **hours}
    return op.put(f"/api/pbx/ivr/{number}", json={"name": "Main", "options": {"1": "600"}, "hours": body})


def row(pbx, table, number):
    return pbx.get_db().execute(f"SELECT * FROM {table} WHERE number = ? AND tenant_id = 1", (number,)).fetchone()


def at(y, mo, d, hh, mm):
    return datetime(y, mo, d, hh, mm, tzinfo=DUBLIN)


def test_the_rule(h):
    main, pbx, op = h
    assert set_hours(op, "menu", "500", periods=CHRISTMAS).status_code == 200
    m = row(pbx, "ivr_menus", "500")
    # Christmas Eve's half day comes first (the shorter), inside Christmas
    assert pbx.hours_state(m, at(2099, 12, 24, 10, 0)) == (True, "")
    assert pbx.hours_state(m, at(2099, 12, 24, 14, 0)) == (False, "vm:201")  # its own: the usual place
    assert pbx.hours_state(m, at(2099, 12, 28, 10, 0)) == (False, "601")  # Christmas: its own place
    # an ordinary week: open on a weekday, the end not included; closed at the weekend
    assert pbx.hours_state(m, at(2099, 12, 7, 9, 0))[0]  # a Monday
    assert pbx.hours_state(m, at(2099, 12, 7, 17, 30)) == (False, "vm:201")
    assert not pbx.hours_state(m, at(2099, 12, 5, 12, 0))[0]  # a Saturday
    # the dialplan checks them in the same order
    text = open(pbx.PORTAL_DIALPLAN).read()
    assert text.index("; Christmas Eve") < text.index("; Christmas\n")


def test_equal_periods_first_listed_wins(h):
    main, pbx, op = h
    set_hours(op, "menu", "500", periods=[
        {"name": "A", "start": "2099-06-01", "end": "2099-06-01", "hours": [["10:00", "11:00"]]},
        {"name": "B", "start": "2099-06-01", "end": "2099-06-01"}])
    m = row(pbx, "ivr_menus", "500")
    assert pbx.hours_state(m, at(2099, 6, 1, 10, 30))[0]


def test_off_and_set_by_hand(h):
    main, pbx, op = h
    sunday = at(2099, 12, 6, 3, 0)
    assert pbx.hours_state(row(pbx, "ivr_menus", "500"), sunday) == (True, "")  # no hours: always open
    set_hours(op, "menu", "500")
    assert op.put("/api/pbx/ivr/500/override", json={"override": "open"}).status_code == 200
    assert pbx.hours_state(row(pbx, "ivr_menus", "500"), sunday)[0]
    assert op.put("/api/pbx/ivr/500/override", json={"override": "closed"}).status_code == 200
    assert pbx.hours_state(row(pbx, "ivr_menus", "500"), at(2099, 12, 7, 10, 0)) == (False, "vm:201")
    assert op.put("/api/pbx/ivr/500/override", json={"override": "maybe"}).status_code == 400
    # a save without hours keeps them
    op.put("/api/pbx/ivr/500", json={"name": "Renamed", "options": {"1": "600"}})
    assert row(pbx, "ivr_menus", "500")["hours_on"] == 1


def test_groups_have_no_hours(h):
    """Hours are a menu's only: two clocks on one call (a menu with hours leading to a group with hours) would
    be hard to follow."""
    main, pbx, op = h
    r = op.put("/api/pbx/ringgroups/600", json={"name": "Office", "members": ["201"], "hours": {
        "on": True, "week": WEEK, "closed_target": "vm:201"}})
    assert r.status_code == 200  # (an old page's hours are ignored)
    assert not row(pbx, "ring_groups", "600")["hours_on"]
    assert "hours" not in op.get("/api/pbx/config").json()["ring_groups"][0]
    assert op.put("/api/pbx/ringgroups/600/override", json={"override": "closed"}).status_code in (404, 405)
    group = open(pbx.PORTAL_DIALPLAN).read().split("exten => 600,1,")[1].split("exten =>")[0]
    assert "Opening hours" not in group


def test_hours_a_group_had_are_switched_off(h):
    main, pbx, op = h
    conn = pbx.get_db()
    conn.execute("UPDATE ring_groups SET hours_on = 1, override = 'closed' WHERE number = '600'")
    conn.commit()
    conn.close()
    pbx.get_db().close()
    g = row(pbx, "ring_groups", "600")
    assert not g["hours_on"] and g["override"] == ""


def test_a_menu_closed_onto_a_group(h):
    main, pbx, op = h
    set_hours(op, "menu", "500", closed_target="601")
    menu = open(pbx.PORTAL_DIALPLAN).read().split("[portal-ivr-500]")[1].split("\n[")[0]
    assert "n(hclosed),Goto(portal-ringgroups,601,1)" in menu
    assert pbx.needs_keypad(pbx.get_db(), "500", 1) and not pbx.needs_keypad(pbx.get_db(), "600", 1)


def test_menu_checks_before_answering(h):
    main, pbx, op = h
    set_hours(op, "menu", "500", closed_target="601")
    menu = open(pbx.PORTAL_DIALPLAN).read().split("[portal-ivr-500]")[1].split("\n[")[0]
    assert menu.index("MENUHOPS") < menu.index("Opening hours") < menu.index("Answer()")


def test_checks(h):
    main, pbx, op = h
    for hours, why in (({"closed_target": ""}, "Choose where"), ({"closed_target": "500"}, "itself"),
                       ({"week": {"mon": [["17:00", "09:00"]]}}, "end after"),
                       ({"week": {"mon": [["09:00", "12:00"], ["11:00", "14:00"]]}}, "overlap"),
                       ({"periods": [{"name": "X", "start": "2099-01-05", "end": "2099-01-01"}]}, "on or after"),
                       ({"periods": [{"name": "X", "start": "2099-01-01", "end": "2099-01-01",
                                      "closed_target": "999"}]}, "isn't"),
                       ({"override": "sometimes"}, "by hand")):
        r = set_hours(op, "menu", "500", **hours)
        assert r.status_code == 400 and why in r.json()["detail"], (hours, r.text)
    # a period that's over is dropped
    assert set_hours(op, "menu", "500", periods=[{"name": "Old", "start": "2001-01-01", "end": "2001-01-02"}]).status_code == 200
    assert json.loads(row(pbx, "ivr_menus", "500")["periods"]) == []


def test_closed_targets_hold_what_they_name(h):
    main, pbx, op = h
    set_hours(op, "menu", "500", closed_target="hangup", periods=[
        {"name": "Christmas", "start": "2099-12-24", "end": "2099-12-26", "closed_target": "vm:203"}])
    r = op.delete("/api/pbx/extensions/203")
    assert r.status_code == 409 and "IVR menu 500" in r.json()["detail"]
    set_hours(op, "menu", "500", closed_target="601")
    r = op.delete("/api/pbx/ringgroups/601")
    assert r.status_code == 409 and "IVR menu 500" in r.json()["detail"]


def test_labels_all_there(h):
    from test_ceilings import jumps_bad
    main, pbx, op = h
    set_hours(op, "menu", "500", periods=CHRISTMAS)
    op.post("/api/pbx/ivr", json={"name": "Closed", "options": {"1": "601"},
                                  "hours": {"on": True, "override": "closed", "closed_target": "500"}})
    assert jumps_bad(open(pbx.PORTAL_DIALPLAN).read()) == []


# -- the schedules of before ----------------------------------------------------------------------

OLD = """CREATE TABLE business_hours (number TEXT NOT NULL, name TEXT NOT NULL, week TEXT NOT NULL DEFAULT '{}',
    holidays TEXT NOT NULL DEFAULT '[]', open_target TEXT NOT NULL, closed_target TEXT NOT NULL,
    override TEXT NOT NULL DEFAULT '', tenant_id INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (tenant_id, number))"""


def old_schedules(pbx, *rows):
    conn = pbx.get_db()
    conn.execute(OLD)
    for r in rows:
        conn.execute("INSERT INTO business_hours (number, name, week, holidays, open_target, closed_target, override) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", r)
    conn.commit()
    conn.close()


def test_schedules_move_onto_their_menus_and_groups(h):
    main, pbx, op = h
    week = json.dumps({"mon": [["09:00", "17:00"]]})
    assert op.post("/api/pbx/ivr", json={"name": "Sales", "options": {"1": "600"}}).status_code == 200  # 501
    conn = pbx.get_db()
    conn.execute("INSERT INTO inbound_routes (did, target, label, tenant_id) VALUES ('35315550000', '400', '', 1)")
    conn.execute("UPDATE ivr_menus SET options = ? WHERE number = '500'", (json.dumps({"1": "401", "2": "202"}),))
    conn.execute("UPDATE ring_groups SET overflow = '400' WHERE number = '601'")
    pbx._set_setting(conn, "inbound_default", "401")
    conn.commit()
    conn.close()
    old_schedules(pbx, ("400", "Office", week, json.dumps(["2099-12-25", "2099-12-26", "2099-12-31"]), "500",
                        "vm:201", ""),
                  ("401", "Sales", week, "[]", "501", "400", "closed"))
    conn = pbx.get_db()  # moves them
    m, g = row(pbx, "ivr_menus", "500"), row(pbx, "ivr_menus", "501")
    assert m["hours_on"] and json.loads(m["week"])["mon"] == [["09:00", "17:00"]] and m["closed_target"] == "vm:201"
    assert [(p["start"], p["end"]) for p in json.loads(m["periods"])] == [("2099-12-25", "2099-12-26"),
                                                                          ("2099-12-31", "2099-12-31")]
    # its closed target was the other schedule: now that one's menu
    assert g["hours_on"] and g["override"] == "closed" and g["closed_target"] == "500"
    # everything that rang a schedule rings its menu or group
    assert conn.execute("SELECT target FROM inbound_routes WHERE did = '35315550000'").fetchone()["target"] == "500"
    assert json.loads(row(pbx, "ivr_menus", "500")["options"]) == {"1": "501", "2": "202"}
    assert row(pbx, "ring_groups", "601")["overflow"] == "500"
    assert pbx.get_settings(conn)["inbound_default"] == "501"
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "business_hours" not in tables and "business_hours_moved" in tables


@pytest.mark.parametrize("schedules", [
    [("400", "Ext", "{}", "[]", "201", "hangup", "")],  # opens to an extension
    [("400", "Group", "{}", "[]", "600", "hangup", "")],  # opens to a ring group (hours are menus' only)
    [("400", "A", "{}", "[]", "500", "hangup", ""), ("401", "B", "{}", "[]", "500", "hangup", "")],  # one menu, two
])
def test_schedules_that_cant_move_stay(h, schedules):
    main, pbx, op = h
    old_schedules(pbx, *schedules)
    conn = pbx.get_db()
    assert conn.execute("SELECT COUNT(*) FROM business_hours").fetchone()[0] == len(schedules)
    assert not row(pbx, "ivr_menus", "500")["hours_on"]
    assert "NOT moved" in open(pbx.CHANGES_LOG_PATH).read()
