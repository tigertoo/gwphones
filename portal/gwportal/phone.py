"""The phone actions, and tenant admins managing their staff.

A tenant admin manages the whole tenant. A user has one extension, bound
by its identity (number and creation time): every action, list and
recording is checked against it, and if the extension is deleted or
replaced the binding ends (sessions too), so a new 201 is never the old
201's user's. Users may rename their own extension and change its
forwarding, voicemail email (to their own address), PIN and phone setup
(emailed to their own address), and play its recordings; only admins
create or switch off extensions, delete recordings (after a warning) and
manage staff. The tenant's last admin can't be demoted or
disabled.

Saves are limited per tenant (each one reloads Asterisk for the whole
server), and Status is cached for a few seconds per tenant. Both are in
memory: the portal runs as one process.
"""
import re
import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import auth, db, gw, mail
from .app import Signed, app, client_ip, create_user, signed_in

SAVES_PER_MINUTE = 20
STATUS_SECONDS = 5
PENDING = {"ok": True, "pending": True, "message": "Saved. It takes effect in a moment."}

_saves: Dict[str, deque] = defaultdict(deque)
_saves_lock = threading.Lock()  # routes run in a thread pool
_status: Dict[str, tuple] = {}
_forwarding: Dict[str, tuple] = {}


def _saving(user):
    """Counts a save against the tenant's limit."""
    with _saves_lock:
        q = _saves[user["tenant_code"]]
        now = time.monotonic()
        while q and q[0] < now - 60:
            q.popleft()
        if len(q) >= SAVES_PER_MINUTE:
            raise auth.Refused("Too many changes at once. Wait a minute, then try again.", 429)
        q.append(now)


def _cached(cache: Dict[str, tuple], user, path: str) -> dict:
    """gwphones' answer for the tenant, asked at most every STATUS_SECONDS
    (each one runs Asterisk commands)."""
    code = user["tenant_code"]
    hit = cache.get(code)
    if hit and hit[0] > time.monotonic() - STATUS_SECONDS:
        return hit[1]
    data = gw.call(user, "GET", path)
    cache[code] = (time.monotonic(), data)
    return data


def _done(result, extra: Optional[dict] = None) -> dict:
    if isinstance(result, gw.Pending):
        return {**PENDING, **(extra or {})}
    return {"ok": True, **(extra or {})}


def _extensions(user) -> List[dict]:
    return gw.call(user, "GET", "/extensions")["extensions"]


def _bound(me: Signed, request: Request, exts: Optional[List[dict]] = None) -> Optional[str]:
    """A user's extension, still the same one; None for an admin."""
    user = me.user
    if user["role"] == "admin":
        return None
    exts = exts if exts is not None else _extensions(user)
    if user["ext"] and any(e["ext"] == user["ext"] and e["created_at"] == user["ext_created"] for e in exts):
        return user["ext"]
    with db.connect() as conn:
        if user["ext"]:
            conn.execute("UPDATE users SET ext = NULL, ext_created = NULL, updated_at = ? WHERE id = ?",
                         (db.iso(), user["id"]))
            auth.end_all_sessions(conn, user["id"])
            db.audit(conn, "extension binding ended", user, client_ip(request),
                     f"extension {user['ext']} was deleted or replaced")
    raise auth.Refused("Your extension has changed or been removed. Ask your admin to set it up again.", 403)


def _may(me: Signed, request: Request, ext: str) -> Optional[str]:
    """An admin may act on any of the tenant's extensions, a user only on
    their own."""
    mine = _bound(me, request)
    if mine is not None and ext != mine:
        raise auth.Refused("Not found.", 404)
    return mine


def _admin(me: Signed):
    if me.user["role"] != "admin":
        raise auth.Refused("Only your organisation's admins can do that.", 403)


def _audit(me: Signed, request: Request, action: str, detail: str = ""):
    with db.connect() as conn:
        db.audit(conn, action, me.user, client_ip(request), detail)


# -- the tenant and its extensions ----------------------------------------------------------

@app.get("/api/tenant")
def api_tenant(me: Signed = Depends(signed_in())):
    t = gw.call(me.user, "GET", "/tenant")
    return {"code": t["code"], "name": t["name"], "status": t["status"]}


@app.get("/api/extensions")
def api_extensions(request: Request, me: Signed = Depends(signed_in())):
    data = gw.call(me.user, "GET", "/extensions")
    exts = data["extensions"]
    mine = _bound(me, request, exts)
    keep = ("ext", "name", "enabled", "vm_email", "record", "vm_nopin", "outbound_cid", "ring_mode", "site_id",
            "default_cid")
    return {"extensions": [{k: e.get(k) for k in keep} for e in exts if mine is None or e["ext"] == mine],
            # what an extension may show on calls out: the organisation's own numbers
            "caller_ids": data.get("caller_ids") or {"default": "", "numbers": []},
            "sites": [{k: x.get(k) for k in ("id", "name", "number", "ext_min", "ext_max", "extensions")}
                      for x in data.get("sites") or []],
            "limits": data.get("limits") or {}}


class NewExtension(BaseModel):
    name: str
    site_id: Optional[int] = None


@app.post("/api/extensions")
def api_new_extension(req: NewExtension, request: Request, me: Signed = Depends(signed_in())):
    _admin(me)
    _saving(me.user)
    r = gw.call(me.user, "POST", "/extensions", json={"name": req.name, "site_id": req.site_id})
    ext = (r.data if isinstance(r, gw.Pending) else r).get("ext")
    _audit(me, request, "extension created", f"{ext} {req.name}")
    return _done(r, {"ext": ext} if ext else None)


class ExtensionChange(BaseModel):
    name: str
    enabled: Optional[bool] = None


@app.put("/api/extensions/{ext}")
def api_change_extension(ext: str, req: ExtensionChange, request: Request, me: Signed = Depends(signed_in())):
    mine = _may(me, request, ext)
    current = next((e for e in _extensions(me.user) if e["ext"] == ext), None)
    if not current:
        raise auth.Refused("Not found.", 404)
    enabled = current["enabled"] if req.enabled is None else req.enabled
    if mine is not None and enabled != current["enabled"]:
        raise auth.Refused("Only your organisation's admins can switch extensions on or off.", 403)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/extensions/{ext}", json={"name": req.name, "enabled": enabled})
    _audit(me, request, "extension changed", f"{ext}: name={req.name}, enabled={enabled}")
    return _done(r)


@app.post("/api/extensions/{ext}/new-password")
def api_new_password(ext: str, request: Request, me: Signed = Depends(signed_in())):
    _may(me, request, ext)
    _saving(me.user)
    r = gw.call(me.user, "POST", f"/extensions/{ext}/reset-password")
    _audit(me, request, "new phone password", ext)
    return _done(r, {"message": "New password made: set the phones up again with a setup link."})


@app.post("/api/extensions/{ext}/new-pin")
def api_new_pin(ext: str, request: Request, me: Signed = Depends(signed_in())):
    _may(me, request, ext)
    _saving(me.user)
    r = gw.call(me.user, "POST", f"/extensions/{ext}/reset-voicemail-pin")
    _audit(me, request, "new voicemail PIN", ext)
    return _done(r, {"message": "New voicemail PIN made: it's in the next setup email."})


class VoicemailPin(BaseModel):
    pin: str


@app.put("/api/extensions/{ext}/voicemail-pin")
def api_choose_pin(ext: str, req: VoicemailPin, request: Request, me: Signed = Depends(signed_in())):
    """The user's own PIN (gwphones turns away weak ones); never logged."""
    _may(me, request, ext)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/extensions/{ext}/voicemail-pin", json={"pin": req.pin})
    _audit(me, request, "voicemail PIN chosen", ext)
    return _done(r, {"message": "PIN saved."})


class NoPin(BaseModel):
    on: bool


@app.put("/api/extensions/{ext}/voicemail-nopin")
def api_voicemail_nopin(ext: str, req: NoPin, request: Request, me: Signed = Depends(signed_in())):
    """*97 from the extension's own phones without the PIN (they've signed
    in with its password already); anywhere else still asks."""
    _may(me, request, ext)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/extensions/{ext}/voicemail-nopin", json={"on": req.on})
    _audit(me, request, "voicemail without PIN " + ("on" if req.on else "off"), ext)
    return _done(r)


class SetupLink(BaseModel):
    app: str = "groundwire"


@app.post("/api/extensions/{ext}/setup-link")
def api_setup_link(ext: str, req: SetupLink, request: Request, me: Signed = Depends(signed_in())):
    _may(me, request, ext)
    r = gw.call(me.user, "POST", f"/extensions/{ext}/setup-link", json={"app": req.app})
    _audit(me, request, "phone setup link made", f"{ext} ({req.app})")
    return {"url": r["url"], "qr": r["qr"], "expires_at": r["expires_at"]}


class SetupEmail(BaseModel):
    apps: List[str]
    to: str = ""


@app.post("/api/extensions/{ext}/setup-email")
def api_setup_email(ext: str, req: SetupEmail, request: Request, me: Signed = Depends(signed_in())):
    mine = _may(me, request, ext)
    # It carries a working setup link and the voicemail PIN: a user's goes
    # to their own address only.
    to = me.user["email"] if mine is not None else req.to.strip()
    _saving(me.user)
    gw.call(me.user, "POST", f"/extensions/{ext}/email-setup", json={"to": to, "apps": req.apps})
    _audit(me, request, "phone setup emailed", f"{ext} to {to}")
    return {"ok": True, "to": to}


class VoicemailEmail(BaseModel):
    email: str = ""


@app.put("/api/extensions/{ext}/voicemail-email")
def api_voicemail_email(ext: str, req: VoicemailEmail, request: Request, me: Signed = Depends(signed_in())):
    mine = _may(me, request, ext)
    email = auth.normal_email(req.email)
    if mine is not None and email not in ("", me.user["email"]):
        raise auth.Refused("Voicemail can only be emailed to your own address.", 403)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/extensions/{ext}/voicemail-email", json={"email": email})
    _audit(me, request, "voicemail email changed", f"{ext} to {email or 'nobody'}")
    return _done(r)


class CallerId(BaseModel):
    outbound_cid: str = ""  # empty: the organisation's main number


@app.put("/api/extensions/{ext}/caller-id")
def api_caller_id(ext: str, req: CallerId, request: Request, me: Signed = Depends(signed_in())):
    """The number an extension shows on calls out: one of the
    organisation's own (gwphones checks), or its main number. An admin
    for any extension, a user for their own."""
    _may(me, request, ext)
    cid = req.outbound_cid.strip()
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/extensions/{ext}/outbound-cid", json={"outbound_cid": cid})
    _audit(me, request, "caller ID changed", f"{ext} shows {cid or 'the main number'}")
    return _done(r)


class RingMode(BaseModel):
    mode: str


@app.put("/api/extensions/{ext}/ring-mode")
def api_ring_mode(ext: str, req: RingMode, request: Request, me: Signed = Depends(signed_in())):
    """How the extension's phones ring: all at once, the desk phone first,
    or the apps only when the desk phone isn't connected. An admin for any
    extension, a user for their own."""
    _may(me, request, ext)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/extensions/{ext}/ring-mode", json={"mode": req.mode})
    _audit(me, request, "ringing changed", f"{ext}: {req.mode}")
    return _done(r)


# -- call queues: signing in and out (staff their own, admins anyone's) ---------------------------

class QueueSignIn(BaseModel):
    signed_in: bool


def _queue_ext(ext: str) -> str:
    if not re.fullmatch(r"[0-9]{3,4}", ext or ""):
        raise auth.Refused("Not found.", 404)
    return ext


@app.get("/api/extensions/{ext}/queues")
def api_ext_queues(ext: str, request: Request, me: Signed = Depends(signed_in())):
    """The queues the extension takes calls for, and whether it's signed in to each."""
    _may(me, request, _queue_ext(ext))
    r = gw.call(me.user, "GET", f"/queues/agent/{ext}")
    return {"queues": [{k: q.get(k) for k in ("number", "name", "signed_in")} for q in r["queues"]],
            "sign_code": r.get("sign_code", "")}


@app.put("/api/extensions/{ext}/queues/{number}")
def api_ext_queue_sign(ext: str, number: str, req: QueueSignIn, request: Request,
                       me: Signed = Depends(signed_in())):
    _may(me, request, _queue_ext(ext))
    if not re.fullmatch(r"[0-9]{3}", number):
        raise auth.Refused("Not found.", 404)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/queues/{number}/agent/{ext}", json={"signed_in": req.signed_in})
    _audit(me, request, "queue sign in" if req.signed_in else "queue sign out", f"{ext}: {number}")
    return _done(r)


# -- sites (admins) -------------------------------------------------------------------------------

class Site(BaseModel):
    name: str
    number: str = ""
    ext_min: Optional[int] = None
    ext_max: Optional[int] = None


class ExtensionSite(BaseModel):
    site_id: Optional[int] = None


@app.post("/api/sites")
def api_new_site(req: Site, request: Request, me: Signed = Depends(signed_in())):
    _admin(me)
    _saving(me.user)
    r = gw.call(me.user, "POST", "/sites", json=req.dict())
    _audit(me, request, "site added", f"{req.name} {req.number} {req.ext_min or ''}-{req.ext_max or ''}")
    return _done(r)


@app.put("/api/sites/{site_id}")
def api_change_site(site_id: int, req: Site, request: Request, me: Signed = Depends(signed_in())):
    _admin(me)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/sites/{site_id}", json=req.dict())
    _audit(me, request, "site changed", f"{site_id}: {req.name} {req.number} {req.ext_min or ''}-{req.ext_max or ''}")
    return _done(r)


@app.delete("/api/sites/{site_id}")
def api_remove_site(site_id: int, request: Request, me: Signed = Depends(signed_in())):
    _admin(me)
    _saving(me.user)
    r = gw.call(me.user, "DELETE", f"/sites/{site_id}")
    _audit(me, request, "site removed", str(site_id))
    return _done(r)


@app.put("/api/extensions/{ext}/site")
def api_extension_site(ext: str, req: ExtensionSite, request: Request, me: Signed = Depends(signed_in())):
    _admin(me)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/extensions/{ext}/site", json={"site_id": req.site_id})
    _audit(me, request, "extension site changed", f"{ext}: {req.site_id or 'none'}")
    return _done(r)


# -- forwarding and do not disturb ----------------------------------------------------------------

@app.get("/api/forwarding")
def api_forwarding(request: Request, me: Signed = Depends(signed_in())):
    mine = _bound(me, request)
    data = _cached(_forwarding, me.user, "/forwarding")
    keep = ("dnd", "always", "busy", "no_answer")
    return {"available": data["available"],
            "extensions": {ext: {k: v.get(k) for k in keep} for ext, v in data["extensions"].items()
                           if mine is None or ext == mine}}


class Forwarding(BaseModel):
    dnd: bool = False
    always: str = ""
    busy: str = ""
    no_answer: str = ""


@app.put("/api/extensions/{ext}/forwarding")
def api_set_forwarding(ext: str, req: Forwarding, request: Request, me: Signed = Depends(signed_in())):
    _may(me, request, ext)
    _saving(me.user)
    gw.call(me.user, "PUT", f"/extensions/{ext}/forwarding", json=req.model_dump())
    _forwarding.pop(me.user["tenant_code"], None)  # show the change at once
    _audit(me, request, "forwarding changed", ext)
    return {"ok": True}


# -- status --------------------------------------------------------------------------------------------

@app.get("/api/status")
def api_status(request: Request, me: Signed = Depends(signed_in())):
    mine = _bound(me, request)
    s = _cached(_status, me.user, "/status/tenant")
    return {"running": s["asterisk_running"],
            "phones": {ext: {"status": v.get("status"),
                             # a desk phone's office address and MAC (to reach its web page): admins only
                             "devices": [{k: d.get(k) for k in ("label", "kind", "online")
                                          + (("lan_ip", "mac") if me.user["role"] == "admin" else ())}
                                         for d in v.get("devices") or []]}
                       for ext, v in s["phones"].items() if mine is None or ext == mine},
            "calls": [{k: c[k] for k in ("ext", "state", "caller_id", "duration_seconds", "recording")}
                      for c in s["calls"] if mine is None or c["ext"] == mine]}


# -- recordings ------------------------------------------------------------------------------------------

def _since_bound(user, name: str) -> bool:
    """A recording made since the user's extension was created: one left
    by an earlier extension with the same number isn't theirs. The file
    name ends with Asterisk's uniqueid, which starts with the call's time
    (seconds since 1970, UTC)."""
    m = _REC_NAME.fullmatch(name)
    if not m or not user["ext_created"]:
        return False
    try:
        return int(m.group(4).split(".")[0]) >= int(datetime.fromisoformat(user["ext_created"]).timestamp())
    except ValueError:
        return False


def _recordings(me: Signed, request: Request, q: str = "") -> List[dict]:
    mine = _bound(me, request)
    data = gw.call(me.user, "GET", "/recordings", params={"ext": mine or "", "q": q})
    return [r for r in data["recordings"]
            if mine is None or (r.get("ext") == mine and _since_bound(me.user, r["name"]))]


# A recording's file name says whose it is: started_ext_other_direction_id.
# (The same pattern as gwphones' REC_NAME_RE.)
_REC_NAME = re.compile(r"[0-9]{8}-[0-9]{6}_([0-9]{3,4})_([0-9]{0,20}|unknown)_(in|out|int|req)_([0-9.]{1,40})\.ulaw")


def _one_recording(me: Signed, request: Request, name: str):
    """A user may only play or delete their own extension's recordings (an
    admin any of the tenant's: gwphones keeps it to the tenant)."""
    mine = _bound(me, request)
    m = _REC_NAME.fullmatch(name)
    if not m or (mine is not None and (m.group(1) != mine or not _since_bound(me.user, name))):
        raise auth.Refused("Recording not found.", 404)


@app.get("/api/recordings")
def api_recordings(request: Request, q: str = "", me: Signed = Depends(signed_in())):
    keep = ("name", "ext", "other", "direction", "started", "seconds")
    return {"recordings": [{k: r.get(k) for k in keep} for r in _recordings(me, request, q)]}


@app.get("/api/recordings/{name}")
def api_recording(name: str, request: Request, download: bool = False, me: Signed = Depends(signed_in())):
    _one_recording(me, request, name)
    r = gw.call(me.user, "GET", f"/recordings/file/{name}", params={"download": download}, raw=True)
    _audit(me, request, "recording played" if not download else "recording downloaded", name)
    return Response(r.content, media_type="audio/wav", headers={
        "Cache-Control": "no-store", "Content-Disposition": r.headers.get("content-disposition", "inline")})


DELETE_WARNING = ("Deleting a recording can't be undone, and recordings may be needed later (a complaint, a "
                  "dispute, a legal request). Delete it anyway?")


@app.delete("/api/recordings/{name}")
def api_delete_recording(name: str, request: Request, confirm: bool = False, me: Signed = Depends(signed_in())):
    """Admins only, and only once they've confirmed the warning: without
    confirm=true the answer is the warning to show them."""
    if me.user["role"] != "admin":
        raise auth.Refused("Only your organisation's admins can delete recordings.", 403)
    _one_recording(me, request, name)
    if not confirm:
        return JSONResponse({"detail": DELETE_WARNING, "confirm_needed": True}, status_code=409)
    _saving(me.user)
    gw.call(me.user, "DELETE", f"/recordings/file/{name}")
    _audit(me, request, "recording deleted", name)
    return {"ok": True}


# -- staff (tenant admins) -----------------------------------------------------------------------------------

def _user_json(u) -> dict:
    return {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"], "ext": u["ext"],
            "two_factor": bool(u["totp_secret"]), "disabled": bool(u["disabled"]),
            "microsoft": u["source"] == "microsoft",  # managed by Microsoft 365 sync
            "invited": not u["pw_hash"] and u["source"] != "microsoft" and not u["ms_oid"]}


def _staff(conn, me: Signed, user_id: int):
    u = conn.execute("SELECT * FROM users WHERE id = ? AND tenant_code = ?", (user_id, me.user["tenant_code"])).fetchone()
    if not u:
        raise auth.Refused("Not found.", 404)
    return u


def _ext_identity(me: Signed, ext: Optional[str]):
    if not ext:
        return None, None
    e = next((e for e in _extensions(me.user) if e["ext"] == ext), None)
    if not e:
        raise auth.Refused(f"There's no extension {ext}.", 400)
    return e["ext"], e["created_at"]


def ext_holder(conn, tenant_code: str, ext: Optional[str], besides: int = 0):
    """The active person (not disabled) already on this extension, if any:
    one person per extension (a disabled one doesn't hold it)."""
    if not ext:
        return None
    return conn.execute("SELECT * FROM users WHERE tenant_code = ? AND ext = ? AND disabled = 0 AND id != ?",
                        (tenant_code, ext, besides)).fetchone()


def _ext_free(conn, tenant_code: str, ext: Optional[str], besides: int = 0):
    holder = ext_holder(conn, tenant_code, ext, besides)
    if holder:
        raise auth.Refused(f"Extension {ext} is already {holder['name'] or holder['email']}'s: one person per "
                           "extension. Change or disable theirs first.", 409)


def _active_admins(conn, tenant_code: str, besides: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM users WHERE tenant_code = ? AND role = 'admin' AND disabled = 0 "
                        "AND id != ?", (tenant_code, besides)).fetchone()[0]


def _send_invite(me: Signed, u):
    tenant = gw.call(me.user, "GET", "/tenant")
    if tenant["status"] != "active":
        raise auth.Refused("This account is suspended: you can't invite anyone.", 403)
    with db.connect() as conn:
        token = auth.new_link(conn, u, "invite")
    try:
        mail.invite(u, tenant["name"], token, me.user["name"] or me.user["email"])
    except mail.NotSent:
        raise auth.Refused("The invitation couldn't be emailed. Try again in a while.", 503)


@app.get("/api/users")
def api_users(me: Signed = Depends(signed_in())):
    _admin(me)
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM users WHERE tenant_code = ? ORDER BY email", (me.user["tenant_code"],)).fetchall()
    # Anyone sharing an extension with another active person (from before this was checked): flagged.
    on = {}
    for u in rows:
        if u["ext"] and not u["disabled"]:
            on[u["ext"]] = on.get(u["ext"], 0) + 1
    return {"users": [{**_user_json(u), "shares_ext": bool(u["ext"] and not u["disabled"] and on[u["ext"]] > 1)}
                      for u in rows]}


class NewUser(BaseModel):
    email: str
    name: str = ""
    role: str = "user"
    ext: Optional[str] = None


@app.post("/api/users")
def api_invite(req: NewUser, request: Request, me: Signed = Depends(signed_in())):
    _admin(me)
    if req.role == "user" and not req.ext:
        raise auth.Refused("Choose the extension this person uses.", 400)
    ext, created = _ext_identity(me, req.ext)
    with db.connect() as conn:
        _ext_free(conn, me.user["tenant_code"], ext if req.role == "user" else None)
        u = create_user(conn, req.email, me.user["tenant_code"], req.role, req.name, ext, created)
        db.audit(conn, "staff invited", me.user, client_ip(request), f"{u['email']} as {u['role']}")
    try:
        _send_invite(me, u)
    except auth.Refused:
        with db.connect() as conn:  # nothing half-made: they can be invited again
            conn.execute("DELETE FROM users WHERE id = ?", (u["id"],))
        raise
    return {"ok": True, "user": _user_json(u)}


@app.post("/api/users/{user_id}/invite-again")
def api_invite_again(user_id: int, request: Request, me: Signed = Depends(signed_in())):
    _admin(me)
    with db.connect() as conn:
        u = _staff(conn, me, user_id)
        if u["pw_hash"]:
            raise auth.Refused("They've already accepted. They can reset their password from the sign-in page.", 400)
        if u["source"] == "microsoft" or u["ms_oid"]:
            raise auth.Refused("They sign in with Microsoft: there's no invitation to send.", 400)
    _send_invite(me, u)
    _audit(me, request, "invitation sent again", u["email"])
    return {"ok": True}


class UserChange(BaseModel):
    name: Optional[str] = None
    role: Optional[str] = None
    ext: Optional[str] = None
    disabled: Optional[bool] = None


@app.put("/api/users/{user_id}")
def api_change_user(user_id: int, req: UserChange, request: Request, me: Signed = Depends(signed_in())):
    _admin(me)
    with db.connect() as conn:
        u = _staff(conn, me, user_id)
    role = req.role or u["role"]
    if role not in ("admin", "user"):
        raise auth.Refused("Unknown role.", 400)
    disabled = u["disabled"] if req.disabled is None else int(req.disabled)
    if u["source"] == "microsoft" and (role != u["role"] or (req.ext is not None and req.ext != u["ext"])):
        raise auth.Refused("Their role and extension come from Microsoft 365: change them there (the group, or "
                           "their custom attribute). You can still disable them here.", 400)
    ext, created = (u["ext"], u["ext_created"]) if req.ext is None else _ext_identity(me, req.ext)
    if role == "user" and not ext:
        raise auth.Refused("Choose the extension this person uses.", 400)
    with db.connect() as conn:
        u = _staff(conn, me, user_id)
        was_admin = u["role"] == "admin" and not u["disabled"]
        if was_admin and (role != "admin" or disabled) and _active_admins(conn, u["tenant_code"], u["id"]) == 0:
            raise auth.Refused("Your organisation needs at least one admin.", 400)
        if not disabled and role == "user" and (ext != u["ext"] or u["disabled"] or role != u["role"]):
            _ext_free(conn, u["tenant_code"], ext, u["id"])  # given an extension, or switched back on
        conn.execute("UPDATE users SET name = ?, role = ?, ext = ?, ext_created = ?, disabled = ?, disabled_by = ?, "
                     "updated_at = ? WHERE id = ?", ((req.name if req.name is not None else u["name"]).strip()[:80], role,
                                                    ext, created, disabled,
                                                    ("admin" if disabled else None) if disabled != u["disabled"]
                                                    else u["disabled_by"], db.iso(), u["id"]))
        if role != u["role"] or disabled != u["disabled"] or ext != u["ext"]:
            auth.end_all_sessions(conn, u["id"], keep_token=me.token if u["id"] == me.user["id"] else "")
        db.audit(conn, "staff changed", me.user, client_ip(request),
                 f"{u['email']}: role={role}, ext={ext}, disabled={bool(disabled)}")
    return {"ok": True}


@app.delete("/api/users/{user_id}")
def api_remove_user(user_id: int, request: Request, me: Signed = Depends(signed_in())):
    """Removes someone from the organisation: their sign-in, sessions,
    passkeys, trusted devices and links go, and their email is free to be
    invited again (here or elsewhere). Their extension stays: it's the
    tenant's. Not yourself (another admin can), and never the last admin.
    The audit log keeps what they did."""
    _admin(me)
    if user_id == me.user["id"]:
        raise auth.Refused("You can't remove yourself. Another admin can, or disable your account.", 400)
    with db.connect() as conn:
        u = _staff(conn, me, user_id)
        if u["role"] == "admin" and not u["disabled"] and _active_admins(conn, u["tenant_code"], u["id"]) == 0:
            raise auth.Refused("Your organisation needs at least one admin.", 400)
        for table in ("sessions", "links", "recovery_codes", "trusted_devices", "passkeys", "webauthn_challenges"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (u["id"],))
        conn.execute("DELETE FROM users WHERE id = ?", (u["id"],))
        db.audit(conn, "staff removed", me.user, client_ip(request), f"{u['email']} ({u['role']})")
    return {"ok": True}
