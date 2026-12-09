import React, { useState } from "react";
import { TargetSelect, describeTarget } from "./IvrSection";

// Call queues: see backend/queues.py. Callers wait, with music and their
// place, for the members signed in; then the overflow.

const STRATEGIES = [["ringall", "Ring everyone signed in"], ["leastrecent", "Longest since their last call"],
  ["fewestcalls", "Fewest calls taken"], ["rrmemory", "Each in turn"], ["linear", "In the order ticked"]];
const EMPTY = { number: "", name: "", strategy: "ringall", ring_time: 20, max_wait: 300, overflow: "", members: [],
  wrapup: 5, max_callers: 0, announce: true };

export default function QueuesSection({ config, send, busy }) {
  const [form, setForm] = useState(null); // null | { ...fields, isNew }
  const queues = config.queues || [];
  const extName = (n) => config.extensions.find((e) => e.ext === n);
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });

  const save = async () => {
    const body = { name: form.name, strategy: form.strategy, ring_time: Number(form.ring_time),
      max_wait: Number(form.max_wait), overflow: form.overflow, members: form.members, wrapup: Number(form.wrapup),
      max_callers: Number(form.max_callers), announce: form.announce };
    const ok = form.isNew
      ? await send("POST", "/queues", { ...body, number: form.number.trim() || null }, "Queue created.")
      : await send("PUT", `/queues/${form.number}`, body, "Queue saved.");
    if (ok) setForm(null);
  };
  const sign = (q, ext, on) => send("PUT", `/queues/${q.number}/agent/${ext}`, { signed_in: on },
    `${ext} signed ${on ? "in to" : "out of"} ${q.name}.`);

  return (
    <section className="panel">
      <h2>Queues</h2>
      <p className="pbx-hint pbx-intro">
        Callers wait with music, told their place, until a member who's signed in is free. Members on a call or on
        do not disturb aren't rung. Staff sign in and out on the portal, or by dialling *45 (all their queues) or
        *45 and the queue's number. After the longest wait, or with nobody signed in, the call goes to the overflow.
        Numbers 300-399. Click a member below to sign them in or out.
      </p>

      {queues.length === 0 && !form && <p className="panel-empty">No queues yet.</p>}
      <ul className="idea-list">
        {queues.map((q) => (
          <li key={q.number} className="idea-item">
            <div className="idea-item-head">
              <span className="idea-priority idea-priority-medium">{q.number}</span>
              <span className="idea-title">{q.name}</span>
              <span className="pbx-hint">
                {STRATEGIES.find(([k]) => k === q.strategy)?.[1]} · {q.ring_time}s a try · wait up to{" "}
                {Math.round(q.max_wait / 6) / 10} min · then {describeTarget(config, q.overflow) || "hang up"}
              </span>
            </div>
            <div className="pbx-chips">
              {q.members.map((m) => {
                const on = q.signed_in.includes(m);
                return (
                  <button key={m} type="button" disabled={busy} className={`pbx-chip ${on ? "" : "pbx-chip-off"}`}
                    title={on ? "Signed in: click to sign out" : "Signed out: click to sign in"}
                    onClick={() => sign(q, m, !on)}>
                    {m} · {extName(m)?.name}{on ? "" : " (out)"}
                  </button>
                );
              })}
            </div>
            <div className="idea-item-foot">
              <button className="ticket-action-btn" onClick={() => setForm({ ...q, isNew: false })}>Edit</button>
              <button className="ticket-action-btn idea-delete-btn" disabled={busy}
                onClick={() => window.confirm(`Delete queue ${q.number} (${q.name})?`) &&
                  send("DELETE", `/queues/${q.number}`, null, "Queue deleted.")}>Delete</button>
            </div>
          </li>
        ))}
      </ul>

      {form ? (
        <div className="idea-item idea-item-editing pbx-gap">
          <div className="idea-form-row">
            {form.isNew && (
              <input className="idea-input pbx-num-input" placeholder="Number" value={form.number}
                title="Leave blank for the next free number (300-399)" onChange={set("number")} />
            )}
            <input className="idea-input pbx-name-input" placeholder="Queue name, e.g. Support" maxLength={40}
              value={form.name} onChange={set("name")} />
            <select className="idea-select pbx-select" value={form.strategy} onChange={set("strategy")}>
              {STRATEGIES.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
          </div>
          <div className="idea-form-row pbx-gap">
            <label className="idea-field">Ring each try
              <input className="idea-input pbx-num-input" type="number" min={5} max={120} value={form.ring_time}
                onChange={set("ring_time")} /> s</label>
            <label className="idea-field">Longest wait
              <input className="idea-input pbx-num-input" type="number" min={30} max={3600} value={form.max_wait}
                onChange={set("max_wait")} /> s</label>
            <label className="idea-field">Break after a call
              <input className="idea-input pbx-num-input" type="number" min={0} max={600} value={form.wrapup}
                onChange={set("wrapup")} /> s</label>
            <label className="idea-field">Most waiting
              <input className="idea-input pbx-num-input" type="number" min={0} max={100} value={form.max_callers}
                onChange={set("max_callers")} /> (0: no limit)</label>
            <label className="pbx-toggle">
              <input type="checkbox" checked={form.announce} onChange={set("announce")} /> Tell callers their place
            </label>
          </div>
          <div className="ticket-action-label pbx-gap">Members (someone added starts signed in)</div>
          <div className="pbx-member-grid">
            {config.extensions.map((e) => (
              <label key={e.ext} className="pbx-toggle">
                <input type="checkbox" checked={form.members.includes(e.ext)}
                  onChange={(ev) => setForm({ ...form,
                    members: ev.target.checked ? [...form.members, e.ext] : form.members.filter((m) => m !== e.ext) })} />
                {e.ext} · {e.name}
              </label>
            ))}
          </div>
          <label className="pbx-field pbx-gap">
            <span>Then, or with nobody signed in</span>
            <TargetSelect config={config} self={form.number} value={form.overflow}
              onChange={(v) => setForm({ ...form, overflow: v })} empty="Hang up" />
          </label>
          <div className="ticket-action-buttons">
            <button className="ticket-action-btn" onClick={() => setForm(null)}>Cancel</button>
            <button className="ticket-action-btn ticket-action-btn-primary"
              disabled={busy || !form.name.trim() || form.members.length === 0} onClick={save}>
              {form.isNew ? "Create queue" : "Save queue"}
            </button>
          </div>
        </div>
      ) : (
        <button className="ticket-action-btn ticket-action-btn-primary pbx-gap" onClick={() => setForm({ ...EMPTY, isNew: true })}>
          New queue
        </button>
      )}
    </section>
  );
}
