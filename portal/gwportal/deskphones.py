"""Desk phones (Yealink, and Cisco 6800 MPP): a tenant's admins add their own phones, move
them between extensions, and see what to enter on the phone. Admins only,
on a router that checks it itself, as in routing.py.

gwphones keeps it to the tenant's own phones and one phone per extension;
a MAC another tenant has is refused without saying so. The phone's
provisioning and web-page passwords are shown to the admin (they're for
the tenant's own phones) but never written to the audit log. Removing a
phone can also give its extension a new SIP password, since a phone
keeps its settings until it's factory-reset.
"""
import re
from typing import List

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from . import auth, gw
from .app import Signed, app, signed_in
from .phone import _audit, _done, _may, _saving
from .routing import admin

router = APIRouter(prefix="/api", dependencies=[Depends(admin)])

PHONE_KEYS = ("mac", "mac_pretty", "ext", "model", "username", "password", "admin_password", "created_at",
              "last_fetch_at", "last_fetch_agent", "firmware", "upgrade_to", "upgrade_stuck", "rps_status", "rps_detail",
              "make", "profile_rule")


def _mac(value: str) -> str:
    """12 hex digits, separators dropped: the only thing that goes into a
    gwphones path."""
    mac = re.sub(r"[\s:.-]", "", value or "").lower()
    if not re.fullmatch(r"[0-9a-f]{12}", mac):
        raise auth.Refused("That doesn't look like a MAC address: 12 letters and digits, on the sticker under the phone.", 400)
    return mac


def _phones(me: Signed) -> dict:
    return gw.call(me.user, "GET", "/desk-phones")


class NewPhone(BaseModel):
    mac: str
    ext: str
    model: str = ""


class PhoneChange(BaseModel):
    ext: str
    model: str = ""


def _phone(p: dict) -> dict:
    out = {k: p.get(k) for k in PHONE_KEYS}
    if out["rps_status"] == "failed":  # its detail can name our settings: a plain message instead
        out["rps_detail"] = "it couldn't be registered just now. Try again later."
    return out


@router.get("/desk-phones")
def api_desk_phones(me: Signed = Depends(admin)):
    r = _phones(me)
    return {"phones": [_phone(p) for p in r["phones"]], "models": r["models"],
            "server_url": r["server_url"], "ready": r["ready"], "repeat_minutes": r["repeat_minutes"],
            "rps": bool(r.get("rps"))}


@router.post("/desk-phones")
def api_new_desk_phone(req: NewPhone, request: Request, me: Signed = Depends(admin)):
    mac = _mac(req.mac)
    _saving(me.user)
    r = gw.call(me.user, "POST", "/desk-phones", json={"mac": mac, "ext": req.ext.strip(), "model": req.model})
    _audit(me, request, "desk phone added", f"{mac} on {req.ext.strip()}")
    data = r.data if isinstance(r, gw.Pending) else r
    return _done(r, {"rps": (data.get("rps") or {}).get("status", "")})


@router.put("/desk-phones/{mac}")
def api_change_desk_phone(mac: str, req: PhoneChange, request: Request, me: Signed = Depends(admin)):
    mac = _mac(mac)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/desk-phones/{mac}", json={"ext": req.ext.strip(), "model": req.model})
    _audit(me, request, "desk phone changed", f"{mac} on {req.ext.strip()}")
    return _done(r)


@router.post("/desk-phones/{mac}/new-password")
def api_desk_phone_new_password(mac: str, request: Request, me: Signed = Depends(admin)):
    mac = _mac(mac)
    _saving(me.user)
    r = gw.call(me.user, "POST", f"/desk-phones/{mac}/new-password")
    _audit(me, request, "desk phone: new provisioning password", mac)
    return _done(r)


@router.post("/desk-phones/{mac}/rps")
def api_desk_phone_rps(mac: str, request: Request, me: Signed = Depends(admin)):
    mac = _mac(mac)
    _saving(me.user)
    r = gw.call(me.user, "POST", f"/desk-phones/{mac}/rps")
    _audit(me, request, "desk phone: Yealink RPS sync", mac)
    return {"ok": True, "registered": (r.get("rps") or {}).get("status") == "registered"}


@router.delete("/desk-phones/{mac}")
def api_remove_desk_phone(mac: str, request: Request, new_sip_password: bool = False, me: Signed = Depends(admin)):
    mac = _mac(mac)
    phone = next((p for p in _phones(me)["phones"] if p["mac"] == mac), None)
    if not phone:
        raise auth.Refused("Not found.", 404)
    _saving(me.user)
    # The new SIP password first: if that fails, the phone is still listed
    # and Remove can simply be tried again.
    if new_sip_password:
        gw.call(me.user, "POST", f"/extensions/{phone['ext']}/reset-password")
        _audit(me, request, "password reset (desk phone removed)", phone["ext"])
    r = gw.call(me.user, "DELETE", f"/desk-phones/{mac}")
    _audit(me, request, "desk phone removed", mac)
    return _done(r)


@router.get("/desk-phones/{mac}/config")
def api_desk_phone_config(mac: str, me: Signed = Depends(admin)):
    """What the phone gets, with its passwords hidden by gwphones."""
    mac = _mac(mac)
    r = gw.call(me.user, "GET", f"/desk-phones/{mac}/config.cfg", raw=True)
    return PlainTextResponse(r.text, headers={"Cache-Control": "no-store"})


app.include_router(router)


# -- The keys on a person's desk phone: staff choose their own, admins anyone's ---------------------------------
# Not on the admins-only router: _may lets a user act on their own extension only (taken from their sign-in,
# never the request); gwphones keeps every key to the tenant's own extensions.

class DeskKey(BaseModel):
    position: int
    target: str
    kind: str = "blf"  # an extension's busy lamp, "group": a ring group's, or "speed": a speed dial (gwphones checks it's the tenant's)
    label: str = ""  # a speed dial's (gwphones makes it safe)


class DeskKeys(BaseModel):
    keys: List[DeskKey]


def _ext(ext: str) -> str:
    """Digits only: the only thing that goes into the gwphones path."""
    if not re.fullmatch(r"\d{2,6}", ext or ""):
        raise auth.Refused("Not found.", 404)
    return ext


def _keys_view(r: dict) -> dict:
    return {k: r.get(k) for k in ("ext", "model", "keys_available", "keys", "options", "groups")}


@app.get("/api/desk-keys/{ext}")
def api_desk_keys(ext: str, request: Request, me: Signed = Depends(signed_in())):
    ext = _ext(ext)
    _may(me, request, ext)
    return _keys_view(gw.call(me.user, "GET", f"/desk-keys/{ext}"))


@app.put("/api/desk-keys/{ext}")
def api_set_desk_keys(ext: str, req: DeskKeys, request: Request, me: Signed = Depends(signed_in())):
    ext = _ext(ext)
    mine = _may(me, request, ext)
    if len(req.keys) > 40:
        raise auth.Refused("Too many keys.", 400)
    _saving(me.user)
    r = gw.call(me.user, "PUT", f"/desk-keys/{ext}", json={"keys": [k.model_dump() for k in req.keys]})
    _audit(me, request, "desk phone keys changed", f"{ext}: {len(req.keys)} keys")
    return {"ok": True, **_keys_view(r.data if isinstance(r, gw.Pending) else r)}


@app.post("/api/desk-keys/{ext}/send")
def api_send_to_phone(ext: str, request: Request, me: Signed = Depends(signed_in())):
    """The phone fetches its settings now, not at its hourly check: staff their own, admins anyone's."""
    ext = _ext(ext)
    _may(me, request, ext)
    r = gw.call(me.user, "POST", f"/desk-keys/{ext}/send")
    _audit(me, request, "desk phone: settings sent", ext)
    return r.data if isinstance(r, gw.Pending) else r
