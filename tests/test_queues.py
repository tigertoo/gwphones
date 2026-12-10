"""Ring groups that queue (queues.py), and every ring group's overflow: the generated queue file, the dialplan,
signing in and out."""
import re

import pytest
from fastapi.testclient import TestClient

from test_alerts import local_client


@pytest.fixture
def q(env, monkeypatch):
    import main, pbx, queues
    op = TestClient(main.app)
    op.headers.update({"Authorization": "Bearer testtoken", "X-PBX-Tenant": "1"})
    for e in ("201", "202", "203"):
        assert op.post("/api/pbx/extensions", json={"ext": e, "name": f"Person {e}"}).status_code == 200
    cli = []
    monkeypatch.setattr(queues, "asterisk_cli", lambda cmd: (cli.append(cmd), "")[1])
    return main, pbx, queues, op, cli


def make(op, **kw):
    body = {"name": "Sales", "members": ["201", "202"], "overflow": "vm:201", "strategy": "queue", **kw}
    r = op.post("/api/pbx/ringgroups", json=body)
    assert r.status_code == 200, r.text
    return r.json()["number"]


def change(op, number, **kw):
    body = {"name": "Sales", "members": ["201", "202"], "overflow": "vm:201", "strategy": "queue", **kw}
    r = op.put(f"/api/pbx/ringgroups/{number}", json=body)
    assert r.status_code == 200, r.text


def group(op, number):
    return next(g for g in op.get("/api/pbx/config").json()["ring_groups"] if g["number"] == number)


def conf(pbx):
    return open(pbx.QUEUES_CONF).read()


def dialplan(pbx):
    return open(pbx.PORTAL_DIALPLAN).read()


def context(text, name):
    m = re.search(rf"^\[{re.escape(name)}\]\n(.*?)(?=^\[|\Z)", text, re.M | re.S)
    assert m, name
    return m.group(1)


def exten(text, ctx, n):
    return context(text, ctx).split(f"exten => {n},")[1].split("exten =>")[0]


def test_queue_file_and_dialplan(q):
    main, pbx, queues, op, cli = q
    number = make(op, queue_order="leastrecent", ring_time=15, max_wait=120, wrapup=10)
    assert number == "600"
    c = conf(pbx)
    assert "[q1001-600]" in c
    assert "strategy = leastrecent" in c and "timeout = 15" in c and "wrapuptime = 10" in c
    assert "ringinuse = no" in c
    assert "member => Local/201@queue-member/n,0,201,PJSIP/201" in c
    assert "member => Local/202@queue-member/n,0,202,PJSIP/202" in c
    rg = exten(dialplan(pbx), "portal-ringgroups", "600")
    assert "Queue(q1001-600,t,,,120)" in rg and "Answer()" in rg
    assert "Set(__RGMARK=rg1001-600)" in rg  # its desk phone key's lamp
    assert "VoiceMail(201@portal,u)" in rg
    assert "exten => *45,1" in context(dialplan(pbx), "portal-features")
    # (the fake Asterisk fails pjsip reload, so the queue reload is checked on its own)
    assert queues.reload_queues(c) == [] and cli[-2:] == ["queue reload all", "queue show q1001-600"]


def test_ordinary_groups_dont_queue(q):
    main, pbx, queues, op, cli = q
    make(op, strategy="ringall", overflow="")
    assert "[q1001-" not in conf(pbx)
    rg = exten(dialplan(pbx), "portal-ringgroups", "600")
    assert "Queue(" not in rg and "Dial(" in rg
    assert "exten => *45" not in dialplan(pbx)  # no queues, no *45


def test_member_leg_never_answers(q):
    """Whatever answers on a member's leg is the member taking the call: only their phones may."""
    main, pbx, queues, op, cli = q
    make(op)
    member = context(dialplan(pbx), "queue-member")
    for bad in ("VoiceMail", "Answer", "call-ext", "Goto(", "FORWARD", "Playback", "Wait(", "LOCAL("):
        assert bad not in member, bad
    assert "Gosub(sub-ring-ext,s,1(${EXTEN}" in member
    assert "DND/${EXTEN}" in member and "Busy(" in member


def test_signed_out_members_left_out(q):
    main, pbx, queues, op, cli = q
    make(op)
    r = op.put("/api/pbx/queues/600/agent/202", json={"signed_in": False})
    assert r.status_code == 200, r.text
    assert r.json()["queues"] == [{"number": "600", "name": "Sales", "signed_in": False}]
    c = conf(pbx)
    assert "Local/201@" in c and "Local/202@" not in c
    # everyone out: the caller goes straight to the overflow, never into the queue
    op.put("/api/pbx/queues/600/agent/201", json={"signed_in": False})
    assert "member =>" not in conf(pbx)
    rg = exten(dialplan(pbx), "portal-ringgroups", "600")
    assert "Queue(" not in rg and "VoiceMail(201@portal,u)" in rg
    # not a member; and an ordinary group has no signing in
    assert op.put("/api/pbx/queues/600/agent/203", json={"signed_in": True}).status_code == 404
    make(op, strategy="hunt", name="Hunt")
    assert op.put("/api/pbx/queues/601/agent/201", json={"signed_in": False}).status_code == 404


def test_editing_keeps_who_is_signed_out(q):
    main, pbx, queues, op, cli = q
    make(op)
    op.put("/api/pbx/queues/600/agent/202", json={"signed_in": False})
    change(op, "600", members=["201", "202", "203"])
    got = group(op, "600")
    assert got["members"] == ["201", "202", "203"] and got["signed_in"] == ["201", "203"]
    # taken off and put back: signed in again
    change(op, "600", members=["201"])
    change(op, "600", members=["201", "202"])
    assert group(op, "600")["signed_in"] == ["201", "202"]


def test_checks(q):
    main, pbx, queues, op, cli = q
    bad = [{"strategy": "random"}, {"queue_order": "random"}, {"max_wait": 5}, {"wrapup": 9999},
           {"max_callers": 500}, {"overflow": "999"}]
    for kw in bad:
        body = {"name": "X", "members": ["201"], "strategy": "queue", **kw}
        assert op.post("/api/pbx/ringgroups", json=body).status_code == 400, kw
    make(op)
    r = op.put("/api/pbx/ringgroups/600", json={"name": "Y", "members": ["201"], "overflow": "600"})
    assert r.status_code == 400


def test_overflow_any_destination_and_held(q):
    main, pbx, queues, op, cli = q
    make(op, strategy="ringall", overflow="")
    make(op, name="Support", overflow="600")
    assert "Goto(portal-ringgroups,600,1)" in exten(dialplan(pbx), "portal-ringgroups", "601")
    r = op.delete("/api/pbx/ringgroups/600")
    assert r.status_code == 409 and "ring group 601" in r.json()["detail"]
    assert op.delete("/api/pbx/ringgroups/601").status_code == 200
    assert op.delete("/api/pbx/ringgroups/600").status_code == 200


def test_overflow_loop_has_a_limit(q):
    main, pbx, queues, op, cli = q
    make(op, overflow="")
    make(op, name="B", overflow="600")
    change(op, "600", overflow="601")
    rg = exten(dialplan(pbx), "portal-ringgroups", "600")
    assert f"GotoIf($[${{RGHOPS}} > {pbx.MAX_GROUP_HOPS}]?stop)" in rg
    # over the limit: hang up, never on to the other group
    lines = rg.splitlines()
    stop = next(i for i, l in enumerate(lines) if "n(stop)" in l)
    assert lines[stop].endswith("Hangup()")
    assert all("Goto(portal-ringgroups" not in l for l in lines[stop:])


def test_labels_all_there(q):
    """Every Goto in the generated dialplan, queues and *45 included, has its label."""
    from test_ceilings import jumps_bad
    main, pbx, queues, op, cli = q
    make(op)
    make(op, name="B", overflow="600", strategy="hunt")
    make(op, name="C", overflow="601")
    op.put("/api/pbx/queues/602/agent/201", json={"signed_in": False})
    op.put("/api/pbx/queues/602/agent/202", json={"signed_in": False})
    assert jumps_bad(dialplan(pbx)) == []


def test_deleting_an_extension_takes_it_out(q):
    main, pbx, queues, op, cli = q
    make(op, overflow="vm:203")
    op.put("/api/pbx/queues/600/agent/202", json={"signed_in": False})
    assert op.delete("/api/pbx/extensions/202").status_code == 200
    got = group(op, "600")
    assert got["members"] == ["201"] and got["signed_in"] == ["201"]
    # the overflow's extension can't go while the group sends calls there
    r = op.delete("/api/pbx/extensions/203")
    assert r.status_code == 409 and "ring group 600" in r.json()["detail"]


def test_old_voicemail_becomes_the_overflow(q):
    main, pbx, queues, op, cli = q
    make(op, strategy="ringall", overflow="")
    conn = pbx.get_db()
    conn.execute("UPDATE ring_groups SET voicemail = '202', overflow = '' WHERE number = '600'")
    conn.commit()
    conn.close()
    pbx.get_db().close()  # the next connection moves it over
    assert group(op, "600")["overflow"] == "vm:202"


def test_star45_toggle(q):
    main, pbx, queues, op, cli = q
    make(op)
    make(op, name="Support", members=["201"])
    token = pbx._lcr_token(pbx.get_db())
    local = local_client(main.app)
    h = {"X-LCR-Token": token}
    assert "exten => _*456XX,1" in context(dialplan(pbx), "portal-features")
    # all of 201's queues: out of both, then in to both
    assert local.get("/pbx-queue/toggle?tenant=1001&ext=201&queue=", headers=h).text == "OUT"
    assert "Local/201@" not in conf(pbx)
    assert local.get("/pbx-queue/toggle?tenant=1001&ext=201&queue=", headers=h).text == "IN"
    assert conf(pbx).count("Local/201@") == 2
    # just one
    assert local.get("/pbx-queue/toggle?tenant=1001&ext=201&queue=601", headers=h).text == "OUT"
    assert conf(pbx).count("Local/201@") == 1
    # not a member, unknown tenant
    assert local.get("/pbx-queue/toggle?tenant=1001&ext=203&queue=", headers=h).text == "NONE"
    assert local.get("/pbx-queue/toggle?tenant=9999&ext=201&queue=", headers=h).text == "NONE"
    # wrong token, or not from this machine
    assert local.get("/pbx-queue/toggle?tenant=1001&ext=201&queue=", headers={"X-LCR-Token": "x"}).status_code == 403
    assert TestClient(main.app).get("/pbx-queue/toggle?tenant=1001&ext=201&queue=", headers=h).status_code == 403
    assert local.get("/pbx-queue/toggle?tenant=1001&ext=201&queue=",
                     headers={**h, "X-Forwarded-For": "1.2.3.4"}).status_code == 403


def test_tenants_queues_apart(q):
    main, pbx, queues, op, cli = q
    r = op.post("/api/pbx/tenants", json={"ext_digits": "3", "name": "Acme", "outbound_cid": "015559999"})
    assert r.status_code == 200, r.text
    conn = pbx.get_db()
    acme = conn.execute("SELECT id, code FROM tenants WHERE name = 'Acme'").fetchone()
    acme_op = TestClient(main.app)
    acme_op.headers.update({"Authorization": "Bearer testtoken", "X-PBX-Tenant": str(acme["id"])})
    acme_op.cookies.set("pbx_tenant", str(acme["id"]))
    assert acme_op.post("/api/pbx/extensions", json={"ext": "201", "name": "A"}).status_code == 200
    make(op)
    make(acme_op, members=["201"], overflow="")
    c = conf(pbx)
    login = f"{acme['code']}201"
    assert f"[q{acme['code']}-600]" in c and f"Local/{login}@queue-member/n,0,201,PJSIP/{login}" in c
    assert f"Queue(q{acme['code']}-600," in context(dialplan(pbx), f"t{acme['code']}-ringgroups")
    # signing in by phone only reaches the tenant's own
    token = pbx._lcr_token(conn)
    local = local_client(main.app)
    assert local.get(f"/pbx-queue/toggle?tenant={acme['code']}&ext=201&queue=", headers={"X-LCR-Token": token}).text == "OUT"
    c = conf(pbx)
    assert f"Local/{login}@" not in c and "Local/201@" in c
