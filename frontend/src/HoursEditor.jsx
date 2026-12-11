import React from "react";
import { TargetSelect } from "./IvrSection";

// Opening hours, on IVR menus and ring groups: see backend/hours.py. The
// week, where closed calls go, special periods (holidays, a half day), and
// open now / closed now by hand. Used in the menu and ring group editors.

const DAYS = [["mon", "Monday"], ["tue", "Tuesday"], ["wed", "Wednesday"], ["thu", "Thursday"], ["fri", "Friday"],
  ["sat", "Saturday"], ["sun", "Sunday"]];
const WEEKDAYS = { mon: [["09:00", "17:30"]], tue: [["09:00", "17:30"]], wed: [["09:00", "17:30"]],
  thu: [["09:00", "17:30"]], fri: [["09:00", "17:30"]], sat: [], sun: [] };
const MAX_RANGES = 4;

function weekSummary(week) {
  const text = (d) => week[d].map(([a, b]) => `${a}-${b}`).join(", ");
  // Run together days with the same hours: "Mon-Fri 09:00-17:30".
  const parts = [];
  DAYS.forEach(([d]) => {
    const last = parts[parts.length - 1];
    if (last && text(last.to) === text(d)) last.to = d;
    else parts.push({ from: d, to: d });
  });
  const cap = (d) => d[0].toUpperCase() + d.slice(1);
  return parts.filter((p) => week[p.from].length)
    .map((p) => `${cap(p.from)}${p.from === p.to ? "" : `-${cap(p.to)}`} ${text(p.from)}`).join(" · ") || "Never open";
}

// Splits the day's last opening around lunch (09:00-17:30 becomes
// 09:00-13:00 and 14:00-17:30), or adds an hour after it.
function addBreak(ranges) {
  const [a, b] = ranges[ranges.length - 1];
  if (a < "13:00" && b > "14:00") return [...ranges.slice(0, -1), [a, "13:00"], ["14:00", b]];
  const h = Number(b.slice(0, 2));
  return h < 23 ? [...ranges, [`${String(h + 1).padStart(2, "0")}${b.slice(2)}`, "23:59"]] : ranges;
}

function WeekEditor({ week, onChange }) {
  const setDay = (d, ranges) => onChange({ ...week, [d]: ranges });
  return (
    <div className="pbx-week">
      {DAYS.map(([d, name]) => (
        <div key={d} className="pbx-week-row">
          <label className="pbx-toggle pbx-week-day">
            <input type="checkbox" checked={week[d].length > 0}
              onChange={(e) => setDay(d, e.target.checked ? [["09:00", "17:30"]] : [])} />
            {name}
          </label>
          {week[d].length === 0 ? <span className="pbx-hint">Closed</span> : (
            <div className="pbx-week-ranges">
              {week[d].map(([a, b], i) => (
                <span key={i} className="pbx-week-range">
                  <input type="time" className="idea-input" value={a} required
                    onChange={(e) => setDay(d, week[d].map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} />
                  –
                  <input type="time" className="idea-input" value={b} required
                    onChange={(e) => setDay(d, week[d].map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
                  {week[d].length > 1 && (
                    <button type="button" className="ticket-action-btn" title="Remove"
                      onClick={() => setDay(d, week[d].filter((_, j) => j !== i))}>×</button>
                  )}
                </span>
              ))}
              {week[d].length < MAX_RANGES && (
                <button type="button" className="ticket-action-btn"
                  onClick={() => setDay(d, addBreak(week[d]))}>Add a break</button>
              )}
            </div>
          )}
          {d === "mon" && week.mon.length > 0 && (
            <button type="button" className="ticket-action-btn pbx-push"
              onClick={() => onChange({ ...week, tue: week.mon, wed: week.mon, thu: week.mon, fri: week.mon })}>
              Same Tue-Fri</button>
          )}
        </div>
      ))}
    </div>
  );
}

export const NO_HOURS = { on: false, week: WEEKDAYS, closed_target: "", override: "", periods: [] };

function RangesEditor({ ranges, onChange }) {
  return (
    <div className="pbx-week-ranges">
      {ranges.length === 0 && <span className="pbx-hint">Closed all day</span>}
      {ranges.map(([a, b], i) => (
        <span key={i} className="pbx-week-range">
          <input type="time" className="idea-input" value={a} required
            onChange={(e) => onChange(ranges.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} />
          –
          <input type="time" className="idea-input" value={b} required
            onChange={(e) => onChange(ranges.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
          <button type="button" className="ticket-action-btn" title="Remove"
            onClick={() => onChange(ranges.filter((_, j) => j !== i))}>×</button>
        </span>
      ))}
      {ranges.length < MAX_RANGES && (
        <button type="button" className="ticket-action-btn"
          onClick={() => onChange(ranges.length ? addBreak(ranges) : [["09:00", "13:00"]])}>
          {ranges.length ? "Add a break" : "Add opening hours"}</button>
      )}
    </div>
  );
}

// value: { on, week, closed_target, override, periods }; self: the menu's or group's own number.
export function HoursEditor({ config, value, onChange, self }) {
  const h = value || NO_HOURS;
  const set = (k, v) => onChange({ ...h, [k]: v });
  const week = Object.fromEntries(DAYS.map(([d]) => [d, h.week?.[d] || []]));
  const periods = h.periods || [];
  const setPeriod = (i, k, v) => set("periods", periods.map((p, j) => (j === i ? { ...p, [k]: v } : p)));
  return (
    <div className="pbx-gap">
      <label className="pbx-toggle">
        <input type="checkbox" checked={h.on} onChange={(e) => set("on", e.target.checked)} />
        Opening hours (otherwise always open)
      </label>
      {h.on && (
        <>
          <WeekEditor week={week} onChange={(w) => set("week", w)} />
          <label className="pbx-field pbx-gap">
            <span>When closed, calls go to</span>
            <TargetSelect config={config} self={self} value={h.closed_target} empty="Choose…"
              onChange={(v) => set("closed_target", v)} />
          </label>
          <div className="ticket-action-label pbx-gap">Special periods (holidays, a half day): before the week on their
            dates; the shorter wins where two overlap</div>
          {periods.map((p, i) => (
            <div key={i} className="idea-form-row pbx-gap">
              <input className="idea-input pbx-name-input" placeholder="e.g. Christmas" maxLength={40} value={p.name}
                onChange={(e) => setPeriod(i, "name", e.target.value)} />
              <input type="date" className="idea-input" value={p.start} onChange={(e) => setPeriod(i, "start", e.target.value)} />
              –
              <input type="date" className="idea-input" value={p.end} onChange={(e) => setPeriod(i, "end", e.target.value)} />
              <RangesEditor ranges={p.hours || []} onChange={(r) => setPeriod(i, "hours", r)} />
              <TargetSelect config={config} self={self} value={p.closed_target || ""} empty="Closed: the usual place"
                onChange={(v) => setPeriod(i, "closed_target", v)} />
              <button type="button" className="ticket-action-btn idea-delete-btn"
                onClick={() => set("periods", periods.filter((_, j) => j !== i))}>Remove</button>
            </div>
          ))}
          <button type="button" className="ticket-action-btn pbx-gap"
            onClick={() => set("periods", [...periods, { name: "", start: "", end: "", hours: [], closed_target: "" }])}>
            Add a special period</button>
        </>
      )}
    </div>
  );
}

// In a menu's or group's list entry: open or closed now, a summary, and switching by hand.
// base: "/ivr/500" or "/ringgroups/600".
export function HoursLine({ hours, base, send, busy }) {
  if (!hours?.on) return null;
  const override = (value, text) => send("PUT", `${base}/override`, { override: value }, text);
  return (
    <div className="pbx-hint">
      <strong>{hours.open_now ? "Open" : "Closed"}</strong>
      {hours.override ? ` (switched ${hours.override} by hand)` : ""} · {weekSummary(hours.week)}
      {(hours.periods || []).map((p) => ` · ${p.name} ${p.start}${p.end !== p.start ? `–${p.end}` : ""}`).join("")}
      {" "}
      {hours.override !== "closed" && <button className="ticket-action-btn" disabled={busy}
        onClick={() => override("closed", "Closed until you switch it back.")}>Close now</button>}
      {hours.override !== "open" && <button className="ticket-action-btn" disabled={busy}
        onClick={() => override("open", "Open until you switch it back.")}>Open now</button>}
      {hours.override && <button className="ticket-action-btn" disabled={busy}
        onClick={() => override("", "Back to its hours.")}>Back to the hours</button>}
    </div>
  );
}
