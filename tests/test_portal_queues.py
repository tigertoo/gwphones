"""The portal's call queues: admins set them up; staff sign themselves in and out, nobody else."""
from test_portal_phone import PW, world  # noqa: F401  (the two-tenant world)


def test_admin_builds_a_queue_and_staff_sign_in_and_out(world):
    admin = world["client"]("admin")
    r = admin.post("/api/queues", json={"name": "Support", "members": ["201", "202"], "overflow": "vm:201",
                                        "max_wait": 120})
    assert r.status_code == 200, r.text
    assert r.json()["number"] == "300"
    data = admin.get("/api/routing").json()
    assert data["queues"][0]["signed_in"] == ["201", "202"] and data["queue_sign_code"] == "*45"
    assert {"value": "300", "label": "300 · Support", "kind": "queue", "enabled": True} in data["destinations"]
    # a menu can send callers to it
    assert admin.post("/api/menus", json={"name": "Welcome", "options": {"1": "300"}}).status_code == 200

    ann = world["client"]("ann")
    assert ann.get("/api/extensions/201/queues").json()["queues"] == [
        {"number": "300", "name": "Support", "signed_in": True}]
    assert ann.put("/api/extensions/201/queues/300", json={"signed_in": False}).status_code == 200
    assert ann.get("/api/extensions/201/queues").json()["queues"][0]["signed_in"] is False
    # only her own
    assert ann.get("/api/extensions/202/queues").status_code == 404
    assert ann.put("/api/extensions/202/queues/300", json={"signed_in": False}).status_code == 404
    # nor can staff change the queue itself
    assert ann.put("/api/queues/300", json={"name": "x", "members": ["201"]}).status_code == 403
    # an admin can sign anyone in
    assert admin.put("/api/extensions/201/queues/300", json={"signed_in": True}).status_code == 200
    assert admin.get("/api/routing").json()["queues"][0]["signed_in"] == ["201", "202"]


def test_other_tenant_untouched(world):
    admin = world["client"]("admin")
    admin.post("/api/queues", json={"name": "Support", "members": ["201"]})
    zoe = world["client"]("main")  # the main tenant's 201
    assert zoe.get("/api/extensions/201/queues").json()["queues"] == []
    assert zoe.put("/api/extensions/201/queues/300", json={"signed_in": False}).status_code == 404
