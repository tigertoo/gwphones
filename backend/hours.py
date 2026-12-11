"""
Opening hours, on IVR menus and ring groups: open by the week (several
openings a day), closed calls sent elsewhere (any destination), "open now"
or "closed now" set by hand, and special periods (Christmas closed, a half
day on Christmas Eve) that come before the week on their dates, each with
its own hours (none: closed all day) and, if wanted, its own place for
closed calls. Hours off: always open.

pbx.py has the rule (hours_state, and hours_lines for the dialplan, at the
start of the menu's or group's call) and stores them in the menu's or
group's own row. Here: the checks for a save (menus and groups take
"hours" in their own requests), the quick open/closed switch, and moving
the schedules of before (numbers 4XX, until 10 December 2026) onto the
menus and groups they opened to.
"""

import json
import re
from datetime import date, datetime, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from pbx import (DAYS, MAIN_TENANT, MAX_PERIODS, PBX_TIMEZONE, _clean_name, _lock, apply_config, changes_log,
                 check_target, current_tenant, get_db, menu_options)

router = APIRouter(prefix="/api/pbx")

TIME_RE = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
MAX_RANGES = 4  # per day: e.g. morning and afternoon, around lunch
MAX_PERIOD_DAYS = 366
OVERRIDES = ("", "open", "closed")
HOURS_COLUMNS = ("hours_on", "week", "closed_target", "override", "periods")
_warned = []  # a move that couldn't happen: said once a run, not on every request


class Period(BaseModel):
    name: str = ""
    start: str  # YYYY-MM-DD
    end: str  # YYYY-MM-DD, the last day (the same day for one day)
    hours: List[List[str]] = []  # its openings, each day of it; none: closed all day
    closed_target: str = ""  # where its closed calls go; blank: the usual place


class OpeningHours(BaseModel):
    on: bool = False
    week: Dict[str, List[List[str]]] = {}
    closed_target: str = ""
    override: str = ""
    periods: List[Period] = []


def _today() -> date:
    return datetime.now(timezone.utc).astimezone(ZoneInfo(PBX_TIMEZONE)).date()


def _ranges(ranges: List[List[str]], where: str) -> List[List[str]]:
    out = []
    for r in ranges:
        if len(r) != 2 or not all(TIME_RE.fullmatch(t or "") for t in r):
            raise HTTPException(400, f"Times are like 09:00 or 17:30 ({where}).")
        if r[0] >= r[1]:
            raise HTTPException(400, f"Each opening must end after it starts, on the same day ({where} {r[0]}-{r[1]}).")
        out.append([r[0], r[1]])
    out.sort()
    if len(out) > MAX_RANGES:
        raise HTTPException(400, f"At most {MAX_RANGES} openings a day ({where}).")
    if any(a[1] > b[0] for a, b in zip(out, out[1:])):
        raise HTTPException(400, f"The openings overlap ({where}).")
    return out


def _target(conn, target: str, itself: str, what: str) -> str:
    target = target.strip()
    if not target:
        return ""
    if target == itself:
        raise HTTPException(400, f"{what} can't be this one itself.")
    return check_target(conn, target, extras=True)


def clean_hours(conn, h: OpeningHours, itself: str) -> dict:
    """The columns for a menu's or group's opening hours (HOURS_COLUMNS), checked. itself: its own number."""
    week = {day: _ranges(h.week.get(day, []), day) for day in DAYS}
    if h.override not in OVERRIDES:
        raise HTTPException(400, "Set by hand is open, closed or neither.")
    closed = _target(conn, h.closed_target, itself, "Where closed calls go")
    if h.on and not closed:
        raise HTTPException(400, "Choose where calls go when closed (or hang up).")
    if len(h.periods) > MAX_PERIODS:
        raise HTTPException(400, f"At most {MAX_PERIODS} special periods.")
    periods, today = [], _today().isoformat()
    for p in h.periods:
        name = _clean_name(p.name or "Special hours")
        try:
            start, end = date.fromisoformat(p.start), date.fromisoformat(p.end)
        except ValueError:
            raise HTTPException(400, f"{name}: dates are like 2026-12-24.")
        if end < start:
            raise HTTPException(400, f"{name}: it must end on or after the day it starts.")
        if (end - start).days >= MAX_PERIOD_DAYS:
            raise HTTPException(400, f"{name}: at most a year long.")
        if end.isoformat() < today:
            continue  # over: dropped
        periods.append({"name": name, "start": start.isoformat(), "end": end.isoformat(),
                        "hours": _ranges(p.hours, name),
                        "closed_target": _target(conn, p.closed_target, itself, f"{name}: where closed calls go")})
    return {"hours_on": int(h.on), "week": json.dumps(week), "closed_target": closed, "override": h.override,
            "periods": json.dumps(periods)}


def summary(cols: dict) -> str:
    if not cols["hours_on"]:
        return "hours off"
    week = json.loads(cols["week"])
    days = ", ".join(f"{d} " + " ".join(f"{a}-{b}" for a, b in week[d]) for d in DAYS if week[d])
    periods = "; ".join(f"{p['name']} {p['start']}..{p['end']} "
                        f"{' '.join(f'{a}-{b}' for a, b in p['hours']) or 'closed'}" for p in json.loads(cols["periods"]))
    return (f"hours: open {days or 'never'}; closed -> {cols['closed_target']}"
            f"{'; ' + periods if periods else ''}{'; set ' + cols['override'] if cols['override'] else ''}")


def save_hours(conn, table: str, number: str, h: Optional[OpeningHours]) -> str:
    """Writes a menu's or group's hours (none sent: kept as they are); what changed, for the change log."""
    if h is None:
        return ""
    cols = clean_hours(conn, h, number)
    conn.execute(f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in HOURS_COLUMNS)} WHERE number = ? AND tenant_id = ?",
                 (*[cols[c] for c in HOURS_COLUMNS], number, current_tenant()))
    return "; " + summary(cols)


# -- open now / closed now, set by hand --------------------------------------------------------

class OverrideRequest(BaseModel):
    override: str  # "open", "closed" or "" (by the hours)


def _override(table: str, what: str, number: str, req: OverrideRequest):
    if req.override not in OVERRIDES:
        raise HTTPException(400, "Set by hand is open, closed or neither.")
    with _lock, get_db() as conn:
        if conn.execute(f"UPDATE {table} SET override = ? WHERE number = ? AND tenant_id = ?",
                        (req.override, number, current_tenant())).rowcount == 0:
            raise HTTPException(404, f"{what.capitalize()} not found.")
        conn.commit()
        return apply_config(conn, f"{what.capitalize()} {number}: {req.override or 'by its hours'} now")


@router.put("/ivr/{number}/override")
def api_menu_override(number: str, req: OverrideRequest):
    return _override("ivr_menus", "menu", number, req)


@router.put("/ringgroups/{number}/override")
def api_group_override(number: str, req: OverrideRequest):
    return _override("ring_groups", "ring group", number, req)


# -- the schedules of before -------------------------------------------------------------------

def _holiday_periods(holidays: List[str], name: str) -> List[dict]:
    """Closed days, as periods: each run of days in a row one period."""
    days = sorted({date.fromisoformat(d) for d in holidays if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d or "")})
    runs: List[List[date]] = []
    for d in days:
        if runs and (d - runs[-1][-1]).days == 1:
            runs[-1].append(d)
        else:
            runs.append([d])
    return [{"name": f"{name}: closed", "start": r[0].isoformat(), "end": r[-1].isoformat(), "hours": [],
             "closed_target": ""} for r in runs]


def move_schedules(conn):
    """Once: each schedule (business_hours, 4XX) becomes the opening hours of the menu or ring group it sent
    calls to when open, and everything that rang the schedule rings that instead. All or none, in one
    transaction; the old table is kept, renamed. A schedule that can't move (it opened to an extension,
    voicemail or another schedule, or shares its menu or group with another schedule) stops the move: logged,
    and its table left as it is, so nothing is lost or quietly made always open."""
    has = lambda: conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'business_hours'").fetchone()
    if not has():
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not has():
            conn.rollback()
            return
        schedules = conn.execute("SELECT * FROM business_hours ORDER BY tenant_id, number").fetchall()
        owners, problems = {}, []
        for h in schedules:
            tid, n, to = h["tenant_id"], h["number"], h["open_target"]
            table = next((tb for tb in ("ivr_menus", "ring_groups") if conn.execute(
                f"SELECT 1 FROM {tb} WHERE number = ? AND tenant_id = ?", (to, tid)).fetchone()), None)
            if not table:
                problems.append(f"schedule {n} (tenant {tid}) opens to {to or 'nothing'}, not a menu or ring group")
            elif (tid, to) in [(k[0], v[1]) for k, v in owners.items()]:
                problems.append(f"schedule {n} (tenant {tid}) opens to {to}, as another schedule does")
            else:
                owners[(tid, n)] = (table, to)
        if problems:
            conn.rollback()
            if _warned:
                return
            _warned.append(1)
            changes_log.warning("Business hours NOT moved onto menus and ring groups: " + "; ".join(problems)
                                + ". Change those schedules (README, \"Opening hours\").")
            return
        moved = lambda tid, x: owners[(tid, x)][1] if (tid, x) in owners else x
        for h in schedules:
            tid, n = h["tenant_id"], h["number"]
            table, to = owners[(tid, n)]
            try:
                week = json.loads(h["week"] or "{}")
                holidays = json.loads(h["holidays"] or "[]")
            except ValueError:
                week, holidays = {}, []
            conn.execute(f"UPDATE {table} SET hours_on = 1, week = ?, closed_target = ?, override = ?, periods = ? "
                         "WHERE number = ? AND tenant_id = ?",
                         (json.dumps({d: week.get(d, []) for d in DAYS}), moved(tid, h["closed_target"]),
                          h["override"], json.dumps(_holiday_periods(holidays, h["name"])), to, tid))
        # everything that rang a schedule now rings its menu or group
        for (tid, n), (_, to) in owners.items():
            for sql in ("UPDATE inbound_routes SET target = ? WHERE target = ? AND tenant_id = ?",
                        "UPDATE call_links SET target = ? WHERE target = ? AND tenant_id = ?",
                        "UPDATE ivr_menus SET fallback = ? WHERE fallback = ? AND tenant_id = ?",
                        "UPDATE ring_groups SET overflow = ? WHERE overflow = ? AND tenant_id = ?"):
                conn.execute(sql, (to, n, tid))
            for m in conn.execute("SELECT number, options FROM ivr_menus WHERE tenant_id = ?", (tid,)).fetchall():
                opts = menu_options(m)
                if n in opts.values():
                    conn.execute("UPDATE ivr_menus SET options = ? WHERE number = ? AND tenant_id = ?",
                                 (json.dumps({k: to if v == n else v for k, v in opts.items()}), m["number"], tid))
            if tid == MAIN_TENANT:
                conn.execute("UPDATE settings SET value = ? WHERE key = 'inbound_default' AND value = ?", (to, n))
        conn.execute("ALTER TABLE business_hours RENAME TO business_hours_moved")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    if owners:
        changes_log.info("Business hours moved onto menus and ring groups: "
                         + ", ".join(f"{n} -> {to} (tenant {tid})" for (tid, n), (_, to) in owners.items()))
