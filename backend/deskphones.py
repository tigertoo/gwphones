"""
Desk phones (Yealink), set up through Yealink's redirection service (RPS).

Each phone added here gets its own provisioning username (its MAC) and
password. In RPS the phone's MAC points at a server entry with
<DESKPHONE_BASE_URL>/prov/yealink/ and those credentials, so a
phone out of the box asks RPS where to go, then fetches <mac>.cfg here.
It keeps the URL and credentials and fetches again every
REPEAT_MINUTES, so a renamed, disabled or re-passworded extension reaches
the phone without anyone touching it.

The phone sends no credentials until it's challenged, so any request
without valid ones gets a 401 with WWW-Authenticate. Valid credentials
only fetch that same phone's file, never another MAC's. Failed attempts
are counted per IP and too many get a 429 for a while.

Only <mac>.cfg is served; everything else a Yealink asks for
(y0000000000XX.cfg, <mac>-local.cfg, <mac>.boot...) gets a 404, which the
phone treats as "nothing there". Key names follow Yealink's
auto-provisioning guide for T3x/T4x/T5x (firmware 8x); check a new model
against "view config" before relying on it. The older T41P/T46G (end of
life, last firmware 8x) use the same names.

Line keys: key 1 is the phone's own line; the others are only the ones
chosen for its extension (desk_keys: staff and admins in the portal, the
console), each a busy lamp (BLF), and every other key up to MAX_LINE_KEYS
is cleared, so a removed one goes. A new phone is clean. A phone ignores
keys it doesn't have (a T41P shows 6 a page).

Tenants: each phone belongs to the tenant it was added in (tenant_id) and
is that tenant's through and through: it logs in as the tenant's login
(1002201), registers to the tenant's SIP hostname, and its busy lamps are
the tenant's own extensions (its endpoint subscribes to the tenant's
hints, which are bare extensions). The dashboard only lists and changes
the phones of the tenant it's working on. A MAC is unique on the server.

RPS: with PBX_RPS_ACCESS_KEY/SECRET set (rps.py), adding a phone also
registers it in Yealink RPS with its own provisioning URL and
credentials, so a new or factory-reset phone sets itself up when plugged
in; a new password updates it there and removing the phone removes it.
A failure there never stops the save: it's shown on the phone (Sync with
RPS tries again), and the phone can always be set up by hand. Older,
end-of-life models (T41P, T46G) may not be served by RPS: the console's
Test RPS connection shows what Yealink says about a MAC.

The address: a tenant with its own SIP hostname gets
https://<that hostname>/prov/yealink/, the same name its phones register
to (so it can move with that tenant by DNS); others get
PBX_DESKPHONE_BASE_URL (falls back to PBX_PROVISION_BASE_URL). nginx's
pbx-prov site has to answer for *.sip.<domain> too. A phone's file is
never served under another tenant's hostname.

Firmware (server-wide, the operator's): .rom files uploaded in the console
are kept in FIRMWARE_DIR, and each model can have a target version. A
phone's user agent says what it runs ("Yealink SIP-T46G 28.83.0.120
<mac>"); only when that model has a target and the phone runs something
else does its config carry static.firmware.url, with the phone's own
credentials in it, so a phone already on the target never downloads
again. A phone that doesn't say what it runs isn't touched. If a phone is
still on something else after FIRMWARE_TRIES configs with the line (the
file isn't the version it was labelled, or the phone refuses it), it's
left alone and the console shows it as stuck, rather than downloading it
every hour; choosing the target again tries again. The files are
served only to a phone with valid credentials.
It must be a site with an RSA certificate and DHE-RSA ciphers: a T46G on
its last firmware (28.83) speaks TLS 1.2 but offers no ECDHE ciphers, so
against an ECDSA certificate the handshake fails before any request
(alert 40, handshake_failure, and nothing in the access log).
"""

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from typing import List, Optional

from pydantic import BaseModel

import rps
from pbx import (_group_numbers, PBX_DB_PATH, PROVISION_BASE_URL, PUBLIC_HOST, PUBLIC_PORT, _client_ip, _lock, _now,
                 asterisk_cli, changes_log, current_tenant, device_label, get_db, parse_registrar, sip_host_for,
                 tenant_names)

router = APIRouter(prefix="/api/pbx")
public_router = APIRouter(prefix="/prov/yealink")
cisco_public_router = APIRouter(prefix="/prov/cisco")

MAC_RE = re.compile(r"^[0-9a-f]{12}$")
YEALINK_MODELS = ["T41P", "T46G", "T31P", "T31G", "T33G", "T34W", "T43U", "T44U", "T46U", "T48U", "T53", "T53W", "T54W",
                  "T57W", "T58W"]
# Cisco 6800 series with Multiplatform (MPP / 3PCC) firmware, and their line keys. Checked on a CP-6861 on
# sip68xx 12.0.7 MPP: the element names, values and busy-lamp format below are the ones it took.
CISCO_LINE_KEYS = {"CP-6821": 2, "CP-6841": 4, "CP-6851": 4, "CP-6861": 4}
MODELS = YEALINK_MODELS + list(CISCO_LINE_KEYS)
CISCO_AGENT_RE = re.compile(r"^Cisco-(CP-\w+?)(?:-3PCC)?/(\d{1,4}(?:\.\d{1,4}){1,4})\b")
REPEAT_MINUTES = 60
VOICEMAIL_NUMBER = "*97"
MAX_ACCOUNTS = 16  # the most SIP accounts any model here has; 2 up are cleared on every Yealink
MAX_LINE_KEYS = 29  # the most any model here has (T48U, T57W); cleared up to this on every Yealink
# Each model's line keys, its own line (key 1) included, pages of keys counted: what the editor offers to fill.
# The T41P (16) checked on the phone; the others not yet. A key beyond a phone's own is ignored by it, so a wrong
# figure only shows too many or too few slots.
YEALINK_LINE_KEYS = {"T41P": 16, "T46G": 27, "T31P": 2, "T31G": 2, "T33G": 4, "T34W": 4, "T43U": 21, "T44U": 21,
                     "T46U": 27, "T48U": 29, "T53": 21, "T53W": 21, "T54W": 27, "T57W": 29, "T58W": 27}
PHONEBOOK_SECONDS = 3600  # how often a phone refreshes its company directory
PICKUP_PREFIX = "**"  # ** + extension answers that extension's ringing call (pbx.py, feature codes)
DESKPHONE_BASE_URL = os.environ.get("PBX_DESKPHONE_BASE_URL", "").rstrip("/") or PROVISION_BASE_URL

FIRMWARE_DIR = os.environ.get("PBX_FIRMWARE_DIR") or os.path.join(os.path.dirname(PBX_DB_PATH) or ".", "firmware")
FIRMWARE_MAX_BYTES = 100 * 1024 * 1024  # a T4x .rom is about 25 MB, a T5x about 80
FIRMWARE_MIN_BYTES = 1024 * 1024
FIRMWARE_TRIES = 3  # configs with the firmware line before giving up on a phone (a wrong version label)
VERSION_RE = re.compile(r"^\d{1,4}(\.\d{1,4}){2,4}$")
AGENT_RE = re.compile(r"^Yealink SIP-(\S+) (\d{1,4}(?:\.\d{1,4}){2,4})\b")

MAX_FAILURES = 10  # per IP per FAILURE_WINDOW seconds, then 429
FAILURE_WINDOW = 600
_failures = defaultdict(deque)
_NO_STORE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}


def clean_mac(value: str) -> str:
    mac = re.sub(r"[\s:.-]", "", value or "").lower()
    if not MAC_RE.match(mac):
        raise HTTPException(400, "MAC address must be 12 hex digits, e.g. 80:5E:C0:12:34:56 (on the sticker under the phone).")
    return mac


def _pretty(mac: str) -> str:
    return ":".join(mac[i:i + 2] for i in range(0, 12, 2)).upper()


def is_cisco(model: str) -> bool:
    return (model or "").upper().startswith("CP-")


def agent_firmware(agent: Optional[str]):
    """(model, version) from a Yealink's user agent, or (None, None). (Only Yealinks get firmware from here.)"""
    m = AGENT_RE.match(agent or "")
    return (m.group(1), m.group(2)) if m else (None, None)


def agent_version(agent: Optional[str]):
    """What a phone of either make says it runs, for showing: a Yealink's, or a Cisco's
    ("Cisco-CP-6861-3PCC/12.0.7 (345da871ceea)" -> 12.0.7)."""
    m = CISCO_AGENT_RE.match(agent or "")
    return m.group(2) if m else agent_firmware(agent)[1]


def firmware_target(conn, model: str):
    return conn.execute("SELECT f.* FROM desk_firmware_targets t JOIN desk_firmware f ON f.id = t.firmware_id "
                        "WHERE t.model = ?", (model,)).fetchone()


def firmware_due(conn, phone, agent: Optional[str]):
    """(the target this phone should install, or None; whether it's stuck:
    sent FIRMWARE_TRIES times and still not on it)."""
    model, version = agent_firmware(agent)
    fw = firmware_target(conn, model) if model else None
    if not fw:
        return None, False
    if fw["version"] == version:
        return None, False
    r = conn.execute("SELECT count FROM desk_firmware_attempts WHERE mac = ? AND firmware_id = ?",
                     (phone["mac"], fw["id"])).fetchone()
    return fw, bool(r and r["count"] >= FIRMWARE_TRIES)


def _firmware_lines(conn, phone, agent: Optional[str], fetching: bool) -> list:
    """static.firmware.url only for a phone that says it runs something
    other than its model's target, and isn't stuck. A real fetch counts
    the try; reporting the target clears them."""
    model, version = agent_firmware(agent)
    if fetching and model:
        conn.execute("DELETE FROM desk_firmware_attempts WHERE mac = ? AND firmware_id IN "
                     "(SELECT id FROM desk_firmware WHERE model = ? AND version = ?)", (phone["mac"], model, version))
    fw, stuck = firmware_due(conn, phone, agent)
    base = server_url(phone["tenant_id"])
    if not fw or not base:
        return []
    if stuck:
        if fetching and conn.execute("UPDATE desk_firmware_attempts SET count = count + 1 WHERE mac = ? AND firmware_id = ? "
                                     "AND count = ?", (phone["mac"], fw["id"], FIRMWARE_TRIES)).rowcount:
            changes_log.info(f"Desk phone {_pretty(phone['mac'])} still on {version} after {FIRMWARE_TRIES} tries at "
                             f"{fw['name']}: left alone. Check the file is the version it was labelled.")
        return []
    if fetching:
        conn.execute("INSERT INTO desk_firmware_attempts (mac, firmware_id, count) VALUES (?, ?, 1) "
                     "ON CONFLICT(mac, firmware_id) DO UPDATE SET count = count + 1", (phone["mac"], fw["id"]))
    scheme, rest = base.split("://", 1)
    return [f"static.firmware.url = {scheme}://{phone['mac']}:{phone['prov_pass']}@{rest}firmware/{fw['name']}", ""]


def build_config(conn, phone, agent: Optional[str] = None, fetching: bool = False) -> str:
    """The phone's <mac>.cfg, for a phone with this user agent. An
    extension that's gone or turned off is sent as a disabled account,
    which logs the phone out."""
    e = conn.execute("SELECT * FROM extensions WHERE ext = ? AND tenant_id = ?",
                     (phone["ext"], phone["tenant_id"])).fetchone()
    lines = ["#!version:1.0.0.1",
             "## Generated by the admin dashboard (Phone System tab, Desk phones).",
             "## Changes made on the phone are overwritten on its next check.",
             "",
             "static.auto_provision.repeat.enable = 1",
             # "Send to phone now" (a SIP NOTIFY check-sync, reboot=false): fetch this file, restarting only if
             # the NOTIFY asks for it (it never does)
             "sip.notify_reboot_enable = 0",
             f"static.auto_provision.repeat.minutes = {REPEAT_MINUTES}",
             # Its web "user" login (user/user from the factory): a long password nobody is shown, as for a
             # Cisco. Before the admin one: both are this one setting, so if a phone kept only the last line it
             # would still be the admin's.
             f"static.security.user_password = user:{yealink_user_password(phone)}",
             f"static.security.user_password = admin:{phone['admin_pass']}",
             # Only Accept Trusted Certificates: checked on the T46G (28.83), which
             # trusts Let's Encrypt's root, so a phone set up with it off turns it on.
             "static.security.trust_certificates = 1",
             # Common Name Validation: the certificate must be for the server it
             # reaches, not just any trusted one. Checked on the T46G against
             # pbx.amapforyourmoney.com and a tenant's *.sip wildcard hostname.
             "static.security.cn_validation = 1",
             "local_time.time_zone = 0",
             "local_time.time_zone_name = Ireland(Dublin)",
             "local_time.summer_time = 2",
             "local_time.ntp_server1 = pool.ntp.org",
             ""]
    lines += _firmware_lines(conn, phone, agent, fetching)
    # Accounts besides its own (2 up), switched off with no password, every time: so nothing set on the phone
    # by hand (another tenant's login, say) stays signed in.
    off = lambda n: [f"account.{n}.enable = 0", f"account.{n}.user_name = ", f"account.{n}.auth_name = ",
                     f"account.{n}.password = ", f"account.{n}.label = "]
    others = [x for n in range(2, MAX_ACCOUNTS + 1) for x in off(n)] + [""]
    if not e or not e["enabled"]:  # logged out
        return "\n".join(lines + off(1) + others)
    name = re.sub(r"[\r\n]", " ", e["name"])
    login = tenant_names(conn, phone["tenant_id"]).login(e["ext"])
    lines += ["account.1.enable = 1",
              f"account.1.label = {name}",
              f"account.1.display_name = {name}",
              f"account.1.auth_name = {login}",
              f"account.1.user_name = {login}",
              f"account.1.password = {e['password']}",
              f"account.1.sip_server.1.address = {sip_host_for(phone['tenant_id'])}",
              f"account.1.sip_server.1.port = {PUBLIC_PORT}",
              "account.1.sip_server.1.transport_type = 2",  # TLS
              "account.1.sip_server.1.expires = 300",
              "account.1.srtp_encryption = 2",  # compulsory, as for the apps
              f"voice_mail.number.1 = {VOICEMAIL_NUMBER}",
              ""] + others
    return "\n".join(lines + _phonebook_lines(conn, phone, e) + _line_keys(conn, e["ext"], phone["tenant_id"], phone["model"]))


def _phonebook_lines(conn, phone, e) -> list:
    """The company directory (directory.py): one remote phone book per site,
    its own first, fetched with its own credentials like its settings, and
    refreshed every hour; the names in it also show for incoming calls."""
    import directory
    base = server_url(phone["tenant_id"])
    if not base:
        return []
    scheme, rest = base.split("://", 1)
    books = directory.books(conn, phone["tenant_id"], e["site_id"])
    lines = ["features.remote_phonebook.enable = 1", f"features.remote_phonebook.flash_time = {PHONEBOOK_SECONDS}",
             # the Directory key lists them too (Directory -> Setting on the phone), after its own contacts
             "directory_setting.remote_phone_book.enable = 1",
             "directory_setting.remote_phone_book.priority = 2",
             "directory_setting.local_directory.enable = 1",
             "directory_setting.local_directory.priority = 1"]
    for n in range(1, directory.MAX_BOOKS + 1):
        if n <= len(books):
            label = re.sub(r"[\r\n]", " ", books[n - 1]["name"])
            lines += [f"remote_phonebook.data.{n}.url = {scheme}://{phone['mac']}:{phone['prov_pass']}@{rest}phonebook/{n}.xml",
                      f"remote_phonebook.data.{n}.name = {label}"]
        else:
            lines += [f"remote_phonebook.data.{n}.url = ", f"remote_phonebook.data.{n}.name = "]
    return lines + [""]


def line_keys_for(model: str) -> int:
    """A model's line keys, its own line included."""
    m = (model or "").upper()
    return CISCO_LINE_KEYS.get(m) or YEALINK_LINE_KEYS.get(m) or MAX_LINE_KEYS


def key_label(ext: str, name: str, site: str = "") -> str:
    """201 Mary, or 201 Mary - Dublin for someone at another site: plain ASCII, one line."""
    text = f"{ext} {name}" + (f" - {site}" if site else "")
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", text)).strip()


# Small screens with room for a few letters a key: their labels are the number and the first word of the name
# only ("201 Mary", not "201 Mary Smith - Dublin"). The T41P checked; the T3x guessed alike.
SHORT_LABEL_MODELS = {"T41P", "T31P", "T31G", "T33G", "T34W"}


def short_label(ext: str, name: str) -> str:
    """201 Mary: the number and the first word of the name, for a small screen."""
    first = (re.sub(r"[\x00-\x1f\x7f]", " ", name or "").split() or [""])[0]
    return f"{ext} {first}".strip()


# a busy lamp for an extension; a ring group's (its calls ringing / answered); a speed dial to any number
KEY_KINDS = ("blf", "group", "speed")
SPEED_NUMBER_RE = re.compile(r"^\+?[0-9*#]{2,20}$")  # what a speed dial key may dial: as typed on the keypad
SPEED_LABEL_MAX = 20


def clean_label(text: str, most: int = SPEED_LABEL_MAX) -> str:
    """A typed label made safe for a phone's settings file: printable ASCII on one line (no newline, so nothing
    can be added to the file), no ; or = (Cisco's key settings), at most `most` characters."""
    text = re.sub(r"[^\x20-\x7e]", " ", text or "")
    return re.sub(r"\s+", " ", re.sub(r"[;=<>&\"]", " ", text)).strip()[:most].strip()


def chosen_keys(conn, own: str, tenant: int) -> list:
    """The keys chosen for an extension, by position: {position, kind, target, name, label, active}. Either kind
    is a busy lamp on the phone: for an extension, or for a ring group (lit while one of its calls rings or is
    answered; press to call the group, or to answer its ringing call: **<number>). A target that's switched off
    or gone keeps its place (active False, a blank key) until it's back or changed."""
    me = conn.execute("SELECT site_id FROM extensions WHERE ext = ? AND tenant_id = ?", (own, tenant)).fetchone()
    my_site = me["site_id"] if me else None
    sites = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM sites WHERE tenant_id = ?", (tenant,))}
    out = []
    for k in conn.execute("SELECT k.position, k.target, k.kind, k.label AS own_label, e.name, e.enabled, e.site_id, g.name AS group_name "
                          "FROM desk_keys k "
                          "LEFT JOIN extensions e ON k.kind = 'blf' AND e.tenant_id = k.tenant_id AND e.ext = k.target "
                          "LEFT JOIN ring_groups g ON k.kind = 'group' AND g.tenant_id = k.tenant_id "
                          "AND g.number = k.target "
                          "WHERE k.tenant_id = ? AND k.ext = ? ORDER BY k.position", (tenant, own)):
        if k["kind"] == "speed":  # any number, labelled as chosen (the number if not)
            own = clean_label(k["own_label"])
            out.append({"position": k["position"], "kind": "speed", "target": k["target"], "name": own, "site": "",
                        "label": own or k["target"], "active": True})
            continue
        if k["kind"] == "group":
            name = k["group_name"] or ""
            out.append({"position": k["position"], "kind": "group", "target": k["target"], "name": name, "site": "",
                        "label": key_label(k["target"], name), "active": k["group_name"] is not None})
            continue
        other_site = sites.get(k["site_id"], "") if k["site_id"] is not None and k["site_id"] != my_site else ""
        out.append({"position": k["position"], "kind": "blf", "target": k["target"], "name": k["name"] or "",
                    "site": other_site, "label": key_label(k["target"], k["name"] or "", other_site),
                    # an unknown kind (one taken out) never shows
                    "active": bool(k["kind"] == "blf" and k["name"] is not None and k["enabled"])})
    return out


def _key_map(conn, own: str, tenant: int, keys: int) -> dict:
    """position -> key, for the active chosen keys that fit a phone with this many keys."""
    return {k["position"]: k for k in chosen_keys(conn, own, tenant) if k["active"] and 2 <= k["position"] <= keys}


def _line_keys(conn, own: str, tenant: int, model: str = "") -> list:
    """The keys chosen for the extension (desk_keys), each a busy lamp: lit
    while that one is on a call, flashing while it rings; pressing it calls
    it, or answers it while it rings. Nothing chosen, nothing shown: every
    other key is cleared, so a removed one goes."""
    chosen = _key_map(conn, own, tenant, line_keys_for(model))
    short = (model or "").upper() in SHORT_LABEL_MODELS
    lines = ["features.pickup.blf_visual_enable = 1",
             # long key labels: the label takes the screen's width rather than being cut at a few letters
             "features.config_dsskey_length = 1",
             # its Pick Up for a ringing busy lamp: ** and the extension (pbx.py's **<ext>)
             f"features.pickup.direct_pickup_code = {PICKUP_PREFIX}", ""]
    for n in range(2, MAX_LINE_KEYS + 1):
        k = chosen.get(n)
        if not k:
            lines += [f"linekey.{n}.type = 0", f"linekey.{n}.value = ", f"linekey.{n}.label = "]
            continue
        if k["kind"] == "speed":
            lines += [f"linekey.{n}.type = 13",  # speed dial
                      f"linekey.{n}.line = 1",
                      f"linekey.{n}.value = {k['target']}",
                      f"linekey.{n}.label = {k['label']}",
                      f"linekey.{n}.pickup_value = "]
            continue
        lines += [f"linekey.{n}.type = 16",  # BLF
                  f"linekey.{n}.line = 1",
                  f"linekey.{n}.value = {k['target']}",
                  f"linekey.{n}.label = {short_label(k['target'], k['name']) if short else k['label']}",
                  # the code only: the phone adds the extension itself (**2000 for 2000)
                  f"linekey.{n}.pickup_value = {PICKUP_PREFIX}"]
    return lines + [""]


# -- Cisco (6800 series, Multiplatform firmware) -------------------------------------------------------------
# A <flat-profile> whose elements are the phone's own setting names (spaces to underscores, _N_ for a line or
# key), as its web page shows them; the CP-6861 ignores names it doesn't know, so every one here was checked on it.
# Built with ElementTree: an extension's name (from Microsoft 365) with & or < can't break the file.
# The company directory is its XML Directory Service (directory.cisco_*). Not for Cisco (yet): firmware upgrades
# (to build when a newer 68xx release can be tested). Its web-page admin
# password is gwphones' own, as for a Yealink (Admin_Password, one its firmware's rules accept).

def _cisco_codes() -> dict:
    """The phone's own feature codes. It handles forwarding and do-not-disturb codes itself (never telling the
    server), so those are cleared and the digits go to gwphones like any other number; pickup becomes gwphones'
    ** (a ringing busy-lamp key dials **<ext>) and *8 (any ringing extension); *97 and *98 stay voicemail."""
    cleared = ["Cfwd_All_Act_Code", "Cfwd_All_Deact_Code", "Cfwd_Busy_Act_Code", "Cfwd_Busy_Deact_Code",
               "Cfwd_No_Ans_Act_Code", "Cfwd_No_Ans_Deact_Code", "DND_Act_Code", "DND_Deact_Code"]
    return {**{k: "" for k in cleared}, "Call_Pickup_Code": PICKUP_PREFIX, "Group_Call_Pickup_Code": "*8"}


def build_cisco(conn, phone) -> str:
    """The phone's <mac>.xml. An extension that's gone or turned off is sent unregistered, which logs it out."""
    import xml.etree.ElementTree as ET
    root = ET.Element("flat-profile")

    def put(name, value):
        ET.SubElement(root, name).text = str(value)

    keys = CISCO_LINE_KEYS.get((phone["model"] or "").upper(), 4)
    put("Profile_Rule", cisco_profile_rule(phone))  # the same again: it keeps its address and login
    # its web page's admin password, gwphones' own (shown in the console and the portal), as for a Yealink
    if _cisco_password_ok(phone["admin_pass"]):
        put("Admin_Password", phone["admin_pass"])
    put("User_Password", cisco_user_password(phone))  # no web "user" login: see cisco_user_password
    put("User_Password_Prompt", "No")
    # The phone's screen menus ask for that user password: with its "Default" that was most feature buttons, so
    # only its Profile Rule asks (Customized), so nobody quietly points a working phone elsewhere. Factory reset
    # stays open for troubleshooting: it clears the Profile Rule and that password too, so it can be set again.
    put("Require_Authentication_for_LCD_Menu_Access", "Customized")
    put("Factory_Reset_Menu", "No")
    put("Profile_Rule_Menu", "Yes")
    put("Resync_Periodic", REPEAT_MINUTES * 60)
    put("Resync_On_Reset", "Yes")
    # "Send to phone now": a SIP NOTIFY resync from the server (over line 1's connection) fetches this profile.
    # Unchallenged: Asterisk can't answer the phone's challenge for one it sends to a contact.
    put("Resync_From_SIP", "Yes")
    put("Auth_Resync-Reboot_1_", "No")
    # Ireland: GMT, summer time from the last Sunday of March 01:00 to the last Sunday of October 02:00
    put("Time_Zone", "GMT")
    put("Daylight_Saving_Time_Enable", "Yes")
    put("Daylight_Saving_Time_Rule", "start=3/-1/7/1;end=10/-1/7/2;save=1")
    put("Primary_NTP_Server", "pool.ntp.org")
    put("Voice_Mail_Number", VOICEMAIL_NUMBER)
    # Encrypted audio (SRTP), which every extension requires: the line's Secure Call Option alone isn't enough on
    # the CP-6861 (it offered plain RTP/AVP and Asterisk refused it, 488); the phone-wide switch has to be on too.
    put("Secure_Call_Serv", "Yes")
    put("Secure_Call_Setting", "Yes")
    # What line keys may do (Voice > Att Console > General). The CP-6861 came with "sd;" (speed dial only): a
    # busy-lamp key was then a "User Error" (amber, an error tone when pressed, updates ignored).
    put("Customizable_PLK_Options", "sd;blf;cp;")
    # the company directory (Directories key > Company directory): gwphones' books, with the phone's own login
    put("XML_Directory_Service_Name", "Company directory")
    put("XML_Directory_Service_URL", server_url(phone["tenant_id"], "cisco") + "directory/")
    put("XML_User_Name", phone["mac"])
    put("XML_Password", phone["prov_pass"])
    for name, value in _cisco_codes().items():
        put(name, value)
    e = conn.execute("SELECT * FROM extensions WHERE ext = ? AND tenant_id = ?",
                     (phone["ext"], phone["tenant_id"])).fetchone()
    for n in range(2, 5):  # one line, the phone's own; its other three off, with no login or password
        for name, value in ((f"Line_Enable_{n}_", "No"), (f"Register_{n}_", "No"), (f"User_ID_{n}_", ""),
                            (f"Auth_ID_{n}_", ""), (f"Password_{n}_", "")):
            put(name, value)
    if not e or not e["enabled"]:
        for name, value in (("Line_Enable_1_", "No"), ("Register_1_", "No"), ("User_ID_1_", ""), ("Password_1_", ""),
                            ("Auth_ID_1_", ""), ("Proxy_1_", ""), ("Station_Display_Name", "")):
            put(name, value)
        return _cisco_xml(root)
    name = re.sub(r"[\r\n]", " ", e["name"])
    login = tenant_names(conn, phone["tenant_id"]).login(e["ext"])
    host = sip_host_for(phone["tenant_id"])
    for key, value in (("Station_Display_Name", name), ("Line_Enable_1_", "Yes"), ("Display_Name_1_", name),
                       ("User_ID_1_", login), ("Auth_ID_1_", login), ("Password_1_", e["password"]),
                       ("Proxy_1_", f"{host}:{PUBLIC_PORT}"), ("Register_1_", "Yes"), ("Register_Expires_1_", 300),
                       ("Use_DNS_SRV_1_", "No"), ("SIP_Transport_1_", "TLS"), ("TLS_Name_Validate_1_", "Yes"),
                       ("Secure_Call_Option_1_", "Required"),  # SRTP, compulsory as for the apps and the Yealinks
                       ("Extension_1_", "1"), ("Short_Name_1_", name), ("Extended_Function_1_", "")):
        put(key, value)
    chosen = _key_map(conn, e["ext"], phone["tenant_id"], keys)
    for n in range(2, keys + 1):
        k = chosen.get(n)
        put(f"Extension_{n}_", "Disabled")
        if not k:  # cleared, so a removed key goes
            put(f"Short_Name_{n}_", "")
            put(f"Extended_Function_{n}_", "")
            continue
        label = re.sub(r"[;=]", " ", k["label"])[:40]
        put(f"Short_Name_{n}_", label)
        # busy lamp + speed dial + call pickup: sub= where the SUBSCRIBE goes, usr= the extension the key is
        # about (what it dials, and whose state it looks for in the updates), both the watched extension. With
        # usr=$USER (the phone's own login) a CP-6861 dialled itself and ignored every update (amber, flashing).
        # $PROXY is line 1's server and port, so it all goes where line 1 registers, over TLS.
        t = k["target"]
        if k["kind"] == "speed":  # dials the number through line 1
            put(f"Extended_Function_{n}_", f"fnc=sd;ext={t}@$PROXY;nme={label}")
            continue
        put(f"Extended_Function_{n}_", f"fnc=blf+sd+cp;sub={t}@$PROXY;usr={t}@$PROXY;nme={label}")
    return _cisco_xml(root)


def _cisco_xml(root) -> str:
    import xml.etree.ElementTree as ET
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def _too_many(ip: str) -> bool:
    """Also forgets an IP once its failures have expired, so scanners
    don't make the table grow for ever."""
    q = _failures.get(ip)
    if q is None:
        return False
    while q and q[0] < time.monotonic() - FAILURE_WINDOW:
        q.popleft()
    if not q:
        _failures.pop(ip, None)
        return False
    return len(q) >= MAX_FAILURES


def _challenge(ip: str, counts: bool = True):
    if counts:
        _failures[ip].append(time.monotonic())
    return Response("Authentication required.", status_code=401, media_type="text/plain",
                    headers={**_NO_STORE, "WWW-Authenticate": 'Basic realm="phone provisioning"'})


def _credentials(request: Request):
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("basic "):
        return None
    try:
        user, _, password = base64.b64decode(auth[6:]).decode().partition(":")
    except Exception:
        return None
    return user.lower(), password


@public_router.get("/{filename}")
def prov_yealink(filename: str, request: Request):
    return _serve(filename, request, "cfg")


@cisco_public_router.get("/{filename}")
def prov_cisco(filename: str, request: Request):
    return _serve(filename, request, "xml")


def _serve(filename: str, request: Request, ext: str):
    """A phone's own file: <mac>.cfg for a Yealink, <mac>.xml for a Cisco (each make only its own), with that
    phone's credentials (HTTP Basic, asked for with a 401)."""
    ip = _client_ip(request)
    if _too_many(ip):
        return Response("Too many attempts. Try again later.", status_code=429, media_type="text/plain",
                        headers={**_NO_STORE, "Retry-After": str(FAILURE_WINDOW)})
    m = re.fullmatch(rf"([0-9a-f]{{12}})\.{ext}", filename.lower())
    if not m:
        return Response("Not found.", status_code=404, media_type="text/plain", headers=_NO_STORE)
    creds = _credentials(request)
    if not creds:
        return _challenge(ip, counts=False)  # the phone's first try never has them
    user, password = creds
    with _lock, get_db() as conn:
        phone = conn.execute("SELECT * FROM desk_phones WHERE mac = ?", (m.group(1),)).fetchone()
        # A phone's credentials only open its own file.
        if not phone or not hmac.compare_digest(user.encode(), phone["mac"].encode()) \
                or not hmac.compare_digest(password.encode(), phone["prov_pass"].encode()) \
                or _host_refused(conn, request, phone["tenant_id"]):
            changes_log.info(f"Desk phone config for {_pretty(m.group(1))} refused from {ip}: wrong credentials")
            return _challenge(ip)
        if is_cisco(phone["model"]) != (ext == "xml"):  # the other make's file: nothing there
            return Response("Not found.", status_code=404, media_type="text/plain", headers=_NO_STORE)
        agent = request.headers.get("user-agent", "")[:160]
        conn.execute("UPDATE desk_phones SET last_fetch_at = ?, last_fetch_ip = ?, last_fetch_agent = ? WHERE mac = ?",
                     (_now(), ip, agent, phone["mac"]))
        if ext == "xml" and not _cisco_password_ok(phone["admin_pass"]):  # one made for a Yealink: a Cisco's own
            conn.execute("UPDATE desk_phones SET admin_pass = ? WHERE mac = ?", (cisco_admin_password(), phone["mac"]))
            phone = conn.execute("SELECT * FROM desk_phones WHERE mac = ?", (phone["mac"],)).fetchone()
        body = build_cisco(conn, phone) if ext == "xml" else build_config(conn, phone, agent, fetching=True)
        conn.commit()
    if ext == "xml":
        if phone["last_fetch_ip"] != ip:
            changes_log.info(f"Desk phone {_pretty(phone['mac'])} (Cisco, tenant {phone['tenant_id']}, ext {phone['ext']}) "
                             f"fetched its config from {ip} ({agent or 'no user agent'})")
        return Response(body, media_type="text/xml", headers=_NO_STORE)
    was, now = agent_firmware(phone["last_fetch_agent"])[1], agent_firmware(agent)[1]
    if was and now and was != now:
        changes_log.info(f"Desk phone {_pretty(phone['mac'])} firmware {was} -> {now}")
    upgrade = re.search(r"^static\.firmware\.url = .*/firmware/(\S+)$", body, flags=re.M)
    if upgrade:
        changes_log.info(f"Desk phone {_pretty(phone['mac'])} on {now} told to upgrade to {upgrade.group(1)}")
    if phone["last_fetch_ip"] != ip:  # every hour otherwise; log only what's new
        changes_log.info(f"Desk phone {_pretty(phone['mac'])} (tenant {phone['tenant_id']}, ext {phone['ext']}) fetched its config "
                         f"from {ip} ({agent or 'no user agent'})")
    return PlainTextResponse(body, headers=_NO_STORE)


# ---------------------------------------------------------------------------
# Dashboard side
# ---------------------------------------------------------------------------

class DeskPhoneRequest(BaseModel):
    mac: str = ""
    ext: str
    model: str = ""


def _ext_exists(conn, ext: str) -> str:
    if not conn.execute("SELECT 1 FROM extensions WHERE ext = ? AND tenant_id = ?", (ext, current_tenant())).fetchone():
        raise HTTPException(400, f"There's no extension {ext}.")
    return ext


def _ext_free(conn, ext: str, mac: str = ""):
    """One phone per extension: an extension takes one device at a time
    (aor-ext, max_contacts 1), so two phones on it would keep logging each
    other out."""
    r = conn.execute("SELECT mac FROM desk_phones WHERE ext = ? AND tenant_id = ? AND mac != ?",
                     (ext, current_tenant(), mac)).fetchone()
    if r:
        raise HTTPException(409, f"Phone {_pretty(r['mac'])} is already on extension {ext}. "
                                 "Give each desk phone its own extension.")


def server_url(tenant: int, make: str = "yealink") -> str:
    """Where the tenant's phones (of that make) fetch their file."""
    if not DESKPHONE_BASE_URL:
        return ""
    host = sip_host_for(tenant)
    if host and host != PUBLIC_HOST:
        return f"https://{host}/prov/{make}/"
    return f"{DESKPHONE_BASE_URL}/prov/{make}/"


CISCO_SYMBOLS = "!#%+-=?@^_"  # none of them special in XML or the profile


def cisco_admin_password() -> str:
    """A web-page password a Cisco takes: its firmware wants upper and lower case, a digit and a symbol."""
    import string
    rest = [secrets.choice(string.ascii_letters + string.digits + CISCO_SYMBOLS) for _ in range(12)]
    pw = [secrets.choice(string.ascii_uppercase), secrets.choice(string.ascii_lowercase),
          secrets.choice(string.digits), secrets.choice(CISCO_SYMBOLS)] + rest
    secrets.SystemRandom().shuffle(pw)
    return "".join(pw)


def yealink_user_password(phone) -> str:
    """A Yealink's web "user" login, made unusable: derived from its provisioning password like
    cisco_user_password (stable between fetches, new with a new one), with no ':' or ','."""
    digest = hmac.new(phone["prov_pass"].encode(), b"yealink web user login " + phone["mac"].encode(), hashlib.sha256)
    return "Aa1-" + base64.b64encode(digest.digest()).decode().translate(str.maketrans("+/=", "-_."))[:24]


def cisco_user_password(phone) -> str:
    """The phone's web "user" login, made unusable: its firmware has no switch to turn it off, so it gets a long
    password nobody is ever shown. Derived from the phone's provisioning password (stable from one fetch to the
    next, new with a new provisioning password), and shaped to the firmware's rules."""
    digest = hmac.new(phone["prov_pass"].encode(), b"cisco web user login " + phone["mac"].encode(), hashlib.sha256)
    body = base64.b64encode(digest.digest()).decode().translate(str.maketrans("+/=", "#%@"))[:20]
    return "Aa1!" + body  # upper, lower, digit and symbol whatever the rest is


def _cisco_password_ok(pw: str) -> bool:
    return (len(pw or "") >= 12 and any(c.isupper() for c in pw) and any(c.islower() for c in pw)
            and any(c.isdigit() for c in pw) and any(c in CISCO_SYMBOLS for c in pw))


def _cisco_passwords(conn, tenant=None):
    """Gives every Cisco (of the tenant) a password its firmware takes, in place of one made for a Yealink."""
    for r in conn.execute("SELECT mac, model, admin_pass FROM desk_phones" + (" WHERE tenant_id = ?" if tenant else ""),
                          (tenant,) if tenant else ()).fetchall():
        if is_cisco(r["model"]) and not _cisco_password_ok(r["admin_pass"]):
            conn.execute("UPDATE desk_phones SET admin_pass = ? WHERE mac = ?", (cisco_admin_password(), r["mac"]))
    conn.commit()


def cisco_profile_rule(phone) -> str:
    """What goes in a Cisco's Voice > Provisioning > Profile Rule: its address, and its login (the phone answers the
    401 with these, as checked on the CP-6861)."""
    base = server_url(phone["tenant_id"], "cisco")
    return f"[--uid {phone['mac']} --pwd {phone['prov_pass']}]{base}{phone['mac']}.xml" if base else ""


def _host_refused(conn, request: Request, tenant: int) -> bool:
    """The request came in under another tenant's own hostname."""
    host = (request.headers.get("host") or "").split(":")[0].lower()
    r = conn.execute("SELECT id FROM tenants WHERE sip_host = ? AND sip_host != ''", (host,)).fetchone()
    return bool(r and r["id"] != tenant)


def rps_sync(mac: str) -> dict:
    """Registers (or updates) the phone in Yealink RPS, outside the lock,
    and records how it went. {"status": registered|elsewhere|failed|"" (RPS
    not set up), "detail": message}."""
    if not rps.ready():
        return {"status": "", "detail": ""}
    with get_db() as conn:
        phone = conn.execute("SELECT * FROM desk_phones WHERE mac = ?", (mac,)).fetchone()
        if not phone or is_cisco(phone["model"]):  # Yealink's service: never a Cisco
            return {"status": "", "detail": ""}
        code = tenant_names(conn, phone["tenant_id"]).code
    rps_id, status, detail = None, "registered", ""
    try:
        url = server_url(phone["tenant_id"])
        if not url:
            raise rps.RpsError("url.invalid")
        rps_id = rps.register(mac, url, phone["prov_pass"], f"gwphones tenant {code}", phone["rps_id"])
    except rps.RpsError as e:
        status = "elsewhere" if e.code == "device.mac.added.by.other" else "failed"
        detail = e.message
        changes_log.info(f"Desk phone {_pretty(mac)}: RPS {status} ({e.code})")
    else:
        changes_log.info(f"Desk phone {_pretty(mac)}: registered in Yealink RPS")
    with _lock, get_db() as conn:
        conn.execute("UPDATE desk_phones SET rps_id = COALESCE(?, rps_id), rps_status = ?, rps_detail = ?, rps_at = ? "
                     "WHERE mac = ?", (rps_id, status, detail, _now(), mac))
        conn.commit()
    return {"status": status, "detail": detail}


def _rps_note(result: dict) -> str:
    if result["status"] == "registered":
        return " It's registered in Yealink RPS: plug it in (or factory-reset it) and it sets itself up."
    if result["status"]:
        return f" Not registered in Yealink RPS: {result['detail']}"
    return ""


def _row(r, conn=None) -> dict:
    cisco = is_cisco(r["model"])
    fw, stuck = firmware_due(conn, r, r["last_fetch_agent"]) if conn is not None and not cisco else (None, False)
    return {"firmware": agent_version(r["last_fetch_agent"]), "upgrade_to": fw["version"] if fw else None,
            "upgrade_stuck": stuck, "make": "cisco" if cisco else "yealink",
            # a Cisco's line for Voice > Provisioning > Profile Rule; its admin password is the one set on it
            "profile_rule": cisco_profile_rule(r) if cisco else "",
            "rps_status": r["rps_status"], "rps_detail": r["rps_detail"], "rps_at": r["rps_at"],
            "mac": r["mac"], "mac_pretty": _pretty(r["mac"]), "ext": r["ext"], "model": r["model"],
            "username": r["mac"], "password": r["prov_pass"], "admin_password": r["admin_pass"],
            "created_at": r["created_at"], "last_fetch_at": r["last_fetch_at"], "last_fetch_ip": r["last_fetch_ip"],
            "last_fetch_agent": r["last_fetch_agent"]}


@router.get("/desk-phones")
def api_desk_phones():
    with _lock, get_db() as conn:
        _cisco_passwords(conn, current_tenant())
        phones = [_row(r, conn) for r in conn.execute("SELECT * FROM desk_phones WHERE tenant_id = ? ORDER BY ext, mac",
                                                 (current_tenant(),))]
    return {"phones": phones, "models": MODELS, "repeat_minutes": REPEAT_MINUTES,
            "server_url": server_url(current_tenant()), "rps": rps.ready(),
            "ready": bool(DESKPHONE_BASE_URL and PUBLIC_HOST)}


@router.post("/desk-phones")
def api_add_desk_phone(req: DeskPhoneRequest):
    mac = clean_mac(req.mac)
    with _lock, get_db() as conn:
        ext = _ext_exists(conn, req.ext.strip())
        _ext_free(conn, ext)
        other = conn.execute("SELECT tenant_id FROM desk_phones WHERE mac = ?", (mac,)).fetchone()
        if other and other["tenant_id"] == current_tenant():
            raise HTTPException(409, f"Phone {_pretty(mac)} is already added.")
        if other:  # another tenant's: don't say so
            changes_log.info(f"Desk phone {_pretty(mac)} not added for tenant {current_tenant()}: it's another tenant's")
            raise HTTPException(409, f"Phone {_pretty(mac)} can't be added. Check the MAC, or contact support.")
        conn.execute("INSERT INTO desk_phones (mac, ext, model, prov_pass, admin_pass, created_at, tenant_id) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (mac, ext, req.model.strip()[:20], secrets.token_urlsafe(18),
                      cisco_admin_password() if is_cisco(req.model) else secrets.token_urlsafe(9), _now(),
                      current_tenant()))
        conn.commit()
    changes_log.info(f"Added desk phone {_pretty(mac)} for extension {ext}")
    if is_cisco(req.model):
        return {"ok": True, "rps": {"status": "", "detail": ""},
                "message": f"Phone {_pretty(mac)} added. On its web page (Voice > Provisioning), set Profile Rule to the "
                           "line shown for it here, then Submit All Changes."}
    result = rps_sync(mac)
    return {"ok": True, "rps": result,
            "message": f"Phone {_pretty(mac)} added." + (_rps_note(result) or " Set it up on its web page (Auto Provision).")}


@router.put("/desk-phones/{mac}")
def api_update_desk_phone(mac: str, req: DeskPhoneRequest):
    mac = clean_mac(mac)
    with _lock, get_db() as conn:
        ext = _ext_exists(conn, req.ext.strip())
        _ext_free(conn, ext, mac)
        if is_cisco(req.model):
            _cisco_passwords(conn, current_tenant())
        if conn.execute("UPDATE desk_phones SET ext = ?, model = ? WHERE mac = ? AND tenant_id = ?",
                        (ext, req.model.strip()[:20], mac, current_tenant())).rowcount == 0:
            raise HTTPException(404, "Phone not found.")
        conn.commit()
    changes_log.info(f"Desk phone {_pretty(mac)} now extension {ext}")
    return {"ok": True, "message": f"Saved. The phone picks it up within {REPEAT_MINUTES} minutes, or when it restarts."}


@router.post("/desk-phones/{mac}/new-password")
def api_desk_phone_password(mac: str):
    mac = clean_mac(mac)
    with _lock, get_db() as conn:
        if conn.execute("UPDATE desk_phones SET prov_pass = ? WHERE mac = ? AND tenant_id = ?",
                        (secrets.token_urlsafe(18), mac, current_tenant())).rowcount == 0:
            raise HTTPException(404, "Phone not found.")
        conn.commit()
    changes_log.info(f"New provisioning password for desk phone {_pretty(mac)}")
    with get_db() as conn:
        model = conn.execute("SELECT model FROM desk_phones WHERE mac = ?", (mac,)).fetchone()["model"]
    if is_cisco(model):
        return {"ok": True, "rps": {"status": "", "detail": ""},
                "message": "New password made: put the new Profile Rule line on the phone's web page (Voice > "
                           "Provisioning), then Submit All Changes. Until then it can't fetch its settings."}
    result = rps_sync(mac)
    if result["status"] == "registered":
        return {"ok": True, "rps": result, "message": "New password made, and Yealink RPS has it: factory-reset the "
                                                      "phone so it fetches again."}
    return {"ok": True, "rps": result, "message": "New password made: enter it on the phone (Auto Provision), then "
                                                  "Autoprovision Now." + _rps_note(result)}


@router.post("/desk-phones/{mac}/rps")
def api_desk_phone_rps(mac: str):
    """Registers the phone in Yealink RPS again (after a failure, or a new
    provisioning address)."""
    mac = clean_mac(mac)
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM desk_phones WHERE mac = ? AND tenant_id = ?", (mac, current_tenant())).fetchone():
            raise HTTPException(404, "Phone not found.")
    if not rps.ready():
        raise HTTPException(400, "Automatic setup (Yealink RPS) isn't switched on for this system.")
    with get_db() as conn:
        if is_cisco(conn.execute("SELECT model FROM desk_phones WHERE mac = ?", (mac,)).fetchone()["model"]):
            raise HTTPException(400, "Yealink RPS is for Yealink phones: a Cisco is set up with its Profile Rule.")
    result = rps_sync(mac)
    return {"ok": True, "registered": result["status"] == "registered", "rps": result,
            "message": "Registered in Yealink RPS." if result["status"] == "registered" else result["detail"]}


@router.delete("/desk-phones/{mac}")
def api_delete_desk_phone(mac: str):
    mac = clean_mac(mac)
    with _lock, get_db() as conn:
        phone = conn.execute("SELECT rps_id FROM desk_phones WHERE mac = ? AND tenant_id = ?", (mac, current_tenant())).fetchone()
        if not phone:
            raise HTTPException(404, "Phone not found.")
        conn.execute("DELETE FROM desk_phones WHERE mac = ?", (mac,))
        conn.execute("DELETE FROM desk_firmware_attempts WHERE mac = ?", (mac,))
        conn.commit()
    changes_log.info(f"Removed desk phone {_pretty(mac)}")
    note = ""
    if phone["rps_id"] and rps.ready():
        try:
            rps.unregister(phone["rps_id"])
            changes_log.info(f"Desk phone {_pretty(mac)}: removed from Yealink RPS")
        except rps.RpsError as e:
            changes_log.info(f"Desk phone {_pretty(mac)}: couldn't remove it from Yealink RPS ({e.code})")
            note = " It's still in Yealink RPS (that failed): remove it there by hand."
    return {"ok": True, "message": f"Phone {_pretty(mac)} removed. It keeps its last settings until it's reset: "
                               "give its extension a new password if the phone has left your hands." + note}


@router.get("/rps/check")
def api_rps_check(mac: str):
    """The console's Test RPS connection: read-only calls to Yealink."""
    mac = clean_mac(mac)
    if not rps.ready():
        raise HTTPException(400, "Set PBX_RPS_ACCESS_KEY and PBX_RPS_ACCESS_SECRET in .env first.")
    result = rps.check(mac)
    changes_log.info(f"RPS connection test for {_pretty(mac)}: "
                     + ", ".join(f"{k} {'ok' if v['ok'] else v['error']}" for k, v in result.items()))
    return {"mac": _pretty(mac), "api": rps.API_URL, **result}


@router.get("/desk-phones/{mac}/config.cfg")
def api_desk_phone_config(mac: str):
    """What the phone gets, with the passwords hidden, for checking."""
    mac = clean_mac(mac)
    with get_db() as conn:
        phone = conn.execute("SELECT * FROM desk_phones WHERE mac = ? AND tenant_id = ?",
                             (mac, current_tenant())).fetchone()
        if not phone:
            raise HTTPException(404, "Phone not found.")
        if is_cisco(phone["model"]):
            body = build_cisco(conn, phone)
    if is_cisco(phone["model"]):
        body = re.sub(r"<(Password_\d+_)>[^<]*</Password_\d+_>", r"<\1>********</\1>", body)
        body = re.sub(r"--pwd [^\]]+\]", "--pwd ********]", body)
        body = re.sub(r"<Admin_Password>[^<]*</Admin_Password>", "<Admin_Password>********</Admin_Password>", body)
        body = re.sub(r"<XML_Password>[^<]*</XML_Password>", "<XML_Password>********</XML_Password>", body)
        body = re.sub(r"<User_Password>[^<]*</User_Password>", "<User_Password>********</User_Password>", body)
        return Response(body, media_type="text/xml", headers=_NO_STORE)
    with get_db() as conn:
        body = build_config(conn, phone, phone["last_fetch_agent"])
    body = re.sub(r"^(account\.\d+\.password = ).+$", r"\1********", body, flags=re.M)
    body = re.sub(r"^(static\.firmware\.url = \w+://)[^@/]+@", r"\1********@", body, flags=re.M)
    body = re.sub(r"^(remote_phonebook\.data\.\d\.url = \w+://)[^@/]+@", r"\1********@", body, flags=re.M)
    body = re.sub(r"^(static\.security\.user_password = (?:admin|user):).*$", r"\1********", body, flags=re.M)
    return PlainTextResponse(body, headers=_NO_STORE)


# ---------------------------------------------------------------------------
# Firmware (server-wide: the console only, never the portal)
# ---------------------------------------------------------------------------

@public_router.get("/phonebook/{name}")
def prov_phonebook(name: str, request: Request):
    """One of the phone's company directory books (directory.books), for
    the phone itself: its credentials, under its own tenant's address."""
    ip = _client_ip(request)
    if _too_many(ip):
        return Response("Too many attempts. Try again later.", status_code=429, media_type="text/plain",
                        headers={**_NO_STORE, "Retry-After": str(FAILURE_WINDOW)})
    m = re.fullmatch(r"([1-5])\.xml", name)
    if not m:
        return Response("Not found.", status_code=404, media_type="text/plain", headers=_NO_STORE)
    creds = _credentials(request)
    if not creds:
        return _challenge(ip, counts=False)
    user, password = creds
    import directory
    with get_db() as conn:
        phone = conn.execute("SELECT * FROM desk_phones WHERE mac = ?", (user,)).fetchone()
        if not phone or not hmac.compare_digest(password.encode(), phone["prov_pass"].encode()) \
                or _host_refused(conn, request, phone["tenant_id"]):
            changes_log.info(f"Phone book {name} refused from {ip}: wrong credentials")
            return _challenge(ip)
        e = conn.execute("SELECT site_id FROM extensions WHERE ext = ? AND tenant_id = ?",
                         (phone["ext"], phone["tenant_id"])).fetchone()
        books = directory.books(conn, phone["tenant_id"], e["site_id"] if e else None)
        n = int(m.group(1))
        if n > len(books):
            return Response("Not found.", status_code=404, media_type="text/plain", headers=_NO_STORE)
        body = directory.book_xml(conn, phone["tenant_id"], books[n - 1])
    return Response(body, media_type="application/xml", headers=_NO_STORE)


# -- The keys chosen for an extension's desk phone (the console, and the portal's admins and staff) -----------

class DeskKey(BaseModel):
    position: int
    target: str
    kind: str = "blf"  # KEY_KINDS
    label: str = ""  # a speed dial's; the others show their extension's or group's name


class DeskKeysRequest(BaseModel):
    keys: List[DeskKey]


def _desk_keys_view(conn, ext: str, tenant: int) -> dict:
    phone = conn.execute("SELECT model FROM desk_phones WHERE ext = ? AND tenant_id = ?", (ext, tenant)).fetchone()
    sites = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM sites WHERE tenant_id = ?", (tenant,))}
    me = conn.execute("SELECT site_id FROM extensions WHERE ext = ? AND tenant_id = ?", (ext, tenant)).fetchone()
    options = [{"ext": r["ext"], "name": r["name"],
                "site": sites.get(r["site_id"], "") if r["site_id"] is not None and r["site_id"] != me["site_id"] else ""}
               for r in conn.execute("SELECT ext, name, site_id FROM extensions WHERE tenant_id = ? AND enabled = 1 "
                                     "AND ext != ? ORDER BY ext", (tenant, ext))]
    groups = [{"number": r["number"], "name": r["name"]}
              for r in conn.execute("SELECT number, name FROM ring_groups WHERE tenant_id = ? ORDER BY number", (tenant,))]
    return {"ext": ext, "model": phone["model"] if phone else "",
            # the keys this phone has besides its own line (key 1); with no phone, as many as any model has
            "keys_available": (line_keys_for(phone["model"]) if phone else MAX_LINE_KEYS) - 1,
            "keys": chosen_keys(conn, ext, tenant), "options": options, "groups": groups}


@router.get("/desk-keys/{ext}")
def api_desk_keys(ext: str):
    tenant = current_tenant()
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM extensions WHERE ext = ? AND tenant_id = ?", (ext, tenant)).fetchone():
            raise HTTPException(404, "Extension not found.")
        return _desk_keys_view(conn, ext, tenant)


@router.put("/desk-keys/{ext}")
def api_set_desk_keys(ext: str, req: DeskKeysRequest):
    """Replaces the extension's keys. Any of the tenant's extensions, never its own or another tenant's. Kept
    even beyond what its phone has (a bigger model shows them); the phone picks them up at its next check."""
    tenant = current_tenant()
    if len(req.keys) > MAX_LINE_KEYS - 1:
        raise HTTPException(400, f"At most {MAX_LINE_KEYS - 1} keys.")
    seen = set()
    for k in req.keys:
        if k.kind not in KEY_KINDS:
            raise HTTPException(400, "A key watches an extension or a ring group.")
        if not 2 <= k.position <= MAX_LINE_KEYS:
            raise HTTPException(400, f"Keys are numbered 2 to {MAX_LINE_KEYS} (key 1 is the phone's own line).")
        if k.position in seen:
            raise HTTPException(400, f"Key {k.position} is chosen twice.")
        seen.add(k.position)
    with _lock, get_db() as conn:
        if not conn.execute("SELECT 1 FROM extensions WHERE ext = ? AND tenant_id = ?", (ext, tenant)).fetchone():
            raise HTTPException(404, "Extension not found.")
        known = {"blf": {r["ext"] for r in conn.execute("SELECT ext FROM extensions WHERE tenant_id = ?", (tenant,))},
                 "group": set(_group_numbers(conn, tenant))}
        current = {(k["position"], k["kind"]): k["target"] for k in chosen_keys(conn, ext, tenant)}
        for k in req.keys:
            target = k.target.strip()
            if k.kind == "speed":
                if not SPEED_NUMBER_RE.match(target):
                    raise HTTPException(400, f"Key {k.position}: a speed dial number is digits (with * # or a "
                                             f"leading +), 2 to 20 of them.")
                continue
            if k.kind == "blf" and target == ext:
                raise HTTPException(400, "Key 1 is already your own line.")
            # one that's gone may stay where it was (blank until it's back), but can't be newly chosen
            if target not in known[k.kind] and current.get((k.position, k.kind)) != target:
                raise HTTPException(400, f"There's no {'ring group' if k.kind == 'group' else 'extension'} "
                                         f"{target[:10]}.")
        conn.execute("DELETE FROM desk_keys WHERE tenant_id = ? AND ext = ?", (tenant, ext))
        conn.executemany("INSERT INTO desk_keys (tenant_id, ext, position, target, kind, label) "
                         "VALUES (?, ?, ?, ?, ?, ?)",
                         [(tenant, ext, k.position, k.target.strip(), k.kind,
                           clean_label(k.label) if k.kind == "speed" else "") for k in req.keys])
        conn.commit()
        changes_log.info(f"Desk phone keys for {ext} (tenant {tenant}): {len(req.keys)} chosen")
        return {"ok": True, **_desk_keys_view(conn, ext, tenant)}


# -- "Send to phone now": a SIP NOTIFY to the desk phone, which then fetches its settings ---------------------
# The NOTIFY types, in /etc/asterisk/pjsip_notify.conf (README, "Send to phone now"): a Yealink's check-sync
# with reboot=false, a Cisco's resync. Sent to the desk phone's own contact only, never the extension's apps.
NOTIFY_TYPES = {"yealink": "gw-yealink-sync", "cisco": "gw-cisco-resync"}
SEND_EVERY = 30  # seconds: once per phone in that time
_sent_at: dict = {}
# a contact URI as Asterisk keeps it, which the phone gave when it registered: checked before it goes into a
# CLI command (nothing that could end it or start another)
CONTACT_URI_RE = re.compile(r"^sips?:[A-Za-z0-9._~%+\-]+@[A-Za-z0-9.\-\[\]:]+(;[A-Za-z0-9._~%\-]+(=[A-Za-z0-9._~%:\-]+)?)*$")


def desk_contact(login: str) -> Optional[str]:
    """The URI of the desk phone registered on this login (endpoint/AOR), not its apps'; None if it isn't."""
    now = time.time()
    for key, info in parse_registrar(asterisk_cli("database show registrar/contact") or "").items():
        if key.partition(";@")[0] != login or device_label(info.get("user_agent", ""))[1] != "desk":
            continue
        try:
            if float(info.get("expiration_time") or 0) and float(info["expiration_time"]) < now:
                continue
        except (TypeError, ValueError):
            pass
        uri = str(info.get("uri") or "")
        if CONTACT_URI_RE.match(uri):
            return uri
    return None


def on_a_call(login: str) -> bool:
    out = asterisk_cli("core show channels concise") or ""
    return any(line.startswith(f"PJSIP/{login}-") for line in out.splitlines())


@router.post("/desk-keys/{ext}/send")
def api_send_to_phone(ext: str):
    """Asks the extension's desk phone to fetch its settings now (keys and all), rather than at its hourly check.
    Not while it's on a call: a phone may restart to apply some changes."""
    tenant = current_tenant()
    with get_db() as conn:
        phone = conn.execute("SELECT mac, model FROM desk_phones WHERE ext = ? AND tenant_id = ?",
                             (ext, tenant)).fetchone()
        if not phone:
            raise HTTPException(404, "There's no desk phone on this extension.")
        login = tenant_names(conn, tenant).login(ext)
    last = _sent_at.get(phone["mac"], 0)
    if time.time() - last < SEND_EVERY:
        raise HTTPException(400, "Sent a moment ago: give the phone a minute.")
    if on_a_call(login):
        raise HTTPException(400, "The phone is on a call: try again when it's finished.")
    uri = desk_contact(login)
    if not uri:
        raise HTTPException(400, "The phone isn't connected right now: it picks the changes up when it's back.")
    kind = "cisco" if (phone["model"] or "").upper() in CISCO_LINE_KEYS else "yealink"
    out = asterisk_cli(f"pjsip send notify {NOTIFY_TYPES[kind]} uri {uri}")
    if out is None:
        raise HTTPException(503, "The phone system isn't answering.")
    if "Unable to find notify type" in out or "No such command" in out:
        changes_log.info(f"Send to phone: notify type {NOTIFY_TYPES[kind]} not set up ({out.strip()[:120]})")
        raise HTTPException(400, "Sending to phones isn't set up on the server yet.")
    _sent_at[phone["mac"]] = time.time()
    changes_log.info(f"Sent settings to {phone['mac']} ({ext}, tenant {tenant}): {out.strip()[:120]}")
    return {"ok": True, "detail": "Sent: the phone fetches its settings now (allow a minute; a Cisco may restart)."}


def _directory_phone(request: Request, what: str):
    """(phone, None) for a request with a phone's own credentials, under its own tenant's address; else
    (None, the response): a 401 to ask for them, 429 after too many wrong ones."""
    ip = _client_ip(request)
    if _too_many(ip):
        return None, Response("Too many attempts. Try again later.", status_code=429, media_type="text/plain",
                              headers={**_NO_STORE, "Retry-After": str(FAILURE_WINDOW)})
    creds = _credentials(request)
    if not creds:
        return None, _challenge(ip, counts=False)
    user, password = creds
    with get_db() as conn:
        phone = conn.execute("SELECT * FROM desk_phones WHERE mac = ?", (user,)).fetchone()
        if not phone or not hmac.compare_digest(password.encode(), phone["prov_pass"].encode()) \
                or _host_refused(conn, request, phone["tenant_id"]):
            changes_log.info(f"{what} refused from {ip}: wrong credentials")
            return None, _challenge(ip)
    return phone, None


def _cisco_books(conn, phone):
    import directory
    e = conn.execute("SELECT site_id FROM extensions WHERE ext = ? AND tenant_id = ?",
                     (phone["ext"], phone["tenant_id"])).fetchone()
    return directory.books(conn, phone["tenant_id"], e["site_id"] if e else None)


@cisco_public_router.get("/directory/")
def prov_cisco_directory(request: Request):
    """A Cisco's XML Directory Service: a menu of its company directory's books (directory.books), or the one
    book itself; the phone's own credentials (XML User Name / Password)."""
    import directory
    phone, refused = _directory_phone(request, "Cisco directory")
    if refused:
        return refused
    base = server_url(phone["tenant_id"], "cisco") + "directory"
    with get_db() as conn:
        books = _cisco_books(conn, phone)
        body = (directory.cisco_book_xml(conn, phone["tenant_id"], books[0], 1, f"{base}/1") if len(books) == 1
                else directory.cisco_menu_xml(books, base))
    return Response(body, media_type="text/xml", headers=_NO_STORE)


@cisco_public_router.get("/directory/{n}")
def prov_cisco_directory_book(n: str, request: Request, page: int = 1):
    import directory
    phone, refused = _directory_phone(request, f"Cisco directory {n}")
    if refused:
        return refused
    if not re.fullmatch(r"[1-9]", n):
        return Response("Not found.", status_code=404, media_type="text/plain", headers=_NO_STORE)
    with get_db() as conn:
        books = _cisco_books(conn, phone)
        if int(n) > len(books):
            return Response("Not found.", status_code=404, media_type="text/plain", headers=_NO_STORE)
        url = server_url(phone["tenant_id"], "cisco") + f"directory/{n}"
        body = directory.cisco_book_xml(conn, phone["tenant_id"], books[int(n) - 1], page, url)
    return Response(body, media_type="text/xml", headers=_NO_STORE)


@public_router.get("/firmware/{name}")
def prov_firmware(name: str, request: Request):
    """A library file, for any phone with valid credentials."""
    ip = _client_ip(request)
    if _too_many(ip):
        return Response("Too many attempts. Try again later.", status_code=429, media_type="text/plain",
                        headers={**_NO_STORE, "Retry-After": str(FAILURE_WINDOW)})
    creds = _credentials(request)
    if not creds:
        return _challenge(ip, counts=False)
    user, password = creds
    with get_db() as conn:
        phone = conn.execute("SELECT * FROM desk_phones WHERE mac = ?", (user,)).fetchone()
        if not phone or not hmac.compare_digest(password.encode(), phone["prov_pass"].encode()):
            changes_log.info(f"Firmware {name[:60]} refused from {ip}: wrong credentials")
            return _challenge(ip)
        fw = conn.execute("SELECT * FROM desk_firmware WHERE name = ?", (name,)).fetchone()
    path = os.path.join(FIRMWARE_DIR, fw["name"]) if fw else None
    if not path or not os.path.isfile(path):
        return Response("Not found.", status_code=404, media_type="text/plain", headers=_NO_STORE)
    changes_log.info(f"Desk phone {_pretty(phone['mac'])} downloading firmware {fw['name']} from {ip}")
    return FileResponse(path, media_type="application/octet-stream", filename=fw["name"], headers=_NO_STORE)


def _fw_row(r) -> dict:
    return {k: r[k] for k in ("id", "model", "version", "name", "size", "sha256", "uploaded_at")}


@router.get("/desk-firmware")
def api_firmware():
    with get_db() as conn:
        files = [_fw_row(r) for r in conn.execute("SELECT * FROM desk_firmware ORDER BY model, version")]
        targets = {r["model"]: r["firmware_id"] for r in conn.execute("SELECT * FROM desk_firmware_targets")}
        fleet = {}  # every tenant's phones, by model and what they run
        for r in conn.execute("SELECT last_fetch_agent FROM desk_phones"):
            model, version = agent_firmware(r["last_fetch_agent"])
            if model:
                fleet.setdefault(model, {}).setdefault(version, 0)
                fleet[model][version] += 1
    return {"files": files, "targets": targets, "fleet": fleet, "models": MODELS,
            "max_mb": FIRMWARE_MAX_BYTES // (1024 * 1024)}


@router.post("/desk-firmware")
async def api_upload_firmware(request: Request, model: str, version: str):
    """The .rom as the request body."""
    model, version = model.strip(), version.strip()
    if model not in MODELS:
        raise HTTPException(400, "Choose the phone model the firmware is for.")
    if not VERSION_RE.match(version):
        raise HTTPException(400, "Enter the version as the phone shows it, e.g. 28.83.0.120.")
    name = f"{model}-{version}.rom"
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM desk_firmware WHERE model = ? AND version = ?", (model, version)).fetchone():
            raise HTTPException(409, f"{model} {version} is already in the library.")
    os.makedirs(FIRMWARE_DIR, exist_ok=True)
    tmp = os.path.join(FIRMWARE_DIR, f".upload-{secrets.token_hex(8)}")
    digest, size, head = hashlib.sha256(), 0, b""
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > FIRMWARE_MAX_BYTES:
                    raise HTTPException(413, f"That's over {FIRMWARE_MAX_BYTES // (1024 * 1024)} MB: not a phone's firmware.")
                if len(head) < 16:
                    head += chunk[:16 - len(head)]
                digest.update(chunk)
                f.write(chunk)
        if head.startswith(b"PK"):
            raise HTTPException(400, "That's a zip file: unzip it and upload the .rom inside.")
        if head.lstrip().lower().startswith((b"<!doctype", b"<html", b"<?xml")):
            raise HTTPException(400, "That's a web page, not firmware: download the .rom again.")
        if size < FIRMWARE_MIN_BYTES:
            raise HTTPException(400, "That's too small to be a phone's firmware.")
        with _lock, get_db() as conn:
            if conn.execute("SELECT 1 FROM desk_firmware WHERE name = ?", (name,)).fetchone():
                raise HTTPException(409, f"{model} {version} is already in the library.")
            os.replace(tmp, os.path.join(FIRMWARE_DIR, name))
            conn.execute("INSERT INTO desk_firmware (model, version, name, size, sha256, uploaded_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (model, version, name, size, digest.hexdigest(), _now()))
            conn.commit()
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    changes_log.info(f"Firmware {name} added to the library ({size} bytes, sha256 {digest.hexdigest()[:12]})")
    return {"ok": True, "message": f"{model} {version} added. Choose it as the target to send it to {model} phones."}


class FirmwareTarget(BaseModel):
    firmware_id: Optional[int] = None  # None: leave that model's phones as they are


@router.put("/desk-firmware/target/{model}")
def api_firmware_target(model: str, req: FirmwareTarget):
    if model not in MODELS:
        raise HTTPException(400, "Unknown model.")
    with _lock, get_db() as conn:
        if req.firmware_id is None:
            conn.execute("DELETE FROM desk_firmware_targets WHERE model = ?", (model,))
            conn.commit()
            changes_log.info(f"Firmware target for {model}: none (phones left as they are)")
            return {"ok": True, "message": f"{model} phones are left on what they run."}
        fw = conn.execute("SELECT * FROM desk_firmware WHERE id = ?", (req.firmware_id,)).fetchone()
        if not fw or fw["model"] != model:
            raise HTTPException(400, f"That firmware isn't for the {model}.")
        conn.execute("DELETE FROM desk_firmware_attempts WHERE firmware_id = ?", (fw["id"],))  # choosing it again retries
        conn.execute("INSERT INTO desk_firmware_targets (model, firmware_id) VALUES (?, ?) "
                     "ON CONFLICT(model) DO UPDATE SET firmware_id = excluded.firmware_id", (model, fw["id"]))
        conn.commit()
    changes_log.info(f"Firmware target for {model}: {fw['version']}")
    return {"ok": True, "message": f"{model} phones on anything else upgrade to {fw['version']} at their next check "
                                   f"(within {REPEAT_MINUTES} minutes, or when they restart)."}


@router.delete("/desk-firmware/{fw_id}")
def api_delete_firmware(fw_id: int):
    with _lock, get_db() as conn:
        fw = conn.execute("SELECT * FROM desk_firmware WHERE id = ?", (fw_id,)).fetchone()
        if not fw:
            raise HTTPException(404, "Not found.")
        if conn.execute("SELECT 1 FROM desk_firmware_targets WHERE firmware_id = ?", (fw_id,)).fetchone():
            raise HTTPException(409, f"{fw['model']} {fw['version']} is the {fw['model']}'s target: choose another first.")
        conn.execute("DELETE FROM desk_firmware WHERE id = ?", (fw_id,))
        conn.execute("DELETE FROM desk_firmware_attempts WHERE firmware_id = ?", (fw_id,))
        conn.commit()
    path = os.path.join(FIRMWARE_DIR, fw["name"])
    if os.path.isfile(path):
        os.remove(path)
    changes_log.info(f"Firmware {fw['name']} removed from the library")
    return {"ok": True, "message": f"{fw['model']} {fw['version']} removed."}
