import React, { useEffect, useState } from "react";
import { get, put } from "./api";
import { Button, useAction } from "./ui";

// The keys on a person's desk phone: key 1 is their own line; each other key
// can watch one of the organisation's extensions (a busy lamp: lit while
// they're on a call, flashing while they ring; press it to call them, or to
// answer their ringing call). Nothing chosen, nothing shown. Kept with the
// extension, so a new phone keeps them.
const label = (o) => `${o.ext} ${o.name}${o.site ? ` - ${o.site}` : ""}`;

export function DeskKeys({ ext, ownName, noPhone }) {
  const [view, setView] = useState(null);
  const [chosen, setChosen] = useState({}); // position -> target
  const a = useAction();

  const take = (v) => {
    setView(v);
    setChosen(Object.fromEntries(v.keys.map((k) => [k.position, k.target])));
  };
  useEffect(() => {
    a.run(() => get(`/desk-keys/${ext}`)).then((v) => v && take(v));
  }, [ext]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!view) return a.show || <p className="muted">Loading…</p>;
  if (!view.model) {
    return <p className="muted">{noPhone || "There's no desk phone on this extension yet."}</p>;
  }
  const slots = Array.from({ length: view.keys_available }, (_, i) => i + 2);
  const last = view.keys_available + 1;
  const extra = Object.entries(chosen).filter(([pos, t]) => Number(pos) > last && t);
  const byExt = Object.fromEntries(view.options.map((o) => [o.ext, o]));
  const stored = Object.fromEntries(view.keys.map((k) => [k.position, k]));
  const set = (pos, target) => setChosen({ ...chosen, [pos]: target });
  const save = async () => {
    const keys = Object.entries(chosen).filter(([, t]) => t).map(([pos, target]) => ({ position: Number(pos), target }));
    const r = await a.run(() => put(`/desk-keys/${ext}`, { keys }),
      "Saved. The phone picks it up at its next check (within the hour), or straight away when it's restarted.");
    if (r) take(r);
  };

  return (
    <div className="block">
      <p className="small muted">
        This {view.model} has {view.keys_available} key{view.keys_available === 1 ? "" : "s"} besides its own line
        {view.keys_available > 5 ? " (across its pages of keys)" : ""}. Give a key someone's extension to see when
        they're on a call or ringing: press it to call them, or to answer their call while it rings.
      </p>
      <div className="key-row">
        <span className="key">1</span>
        <span className="grow">{ext} {ownName || ""} <span className="small muted">(this phone's own line)</span></span>
      </div>
      {slots.map((pos) => {
        const target = chosen[pos] || "";
        const gone = target && !byExt[target];
        return (
          <div key={pos} className="key-row">
            <span className="key">{pos}</span>
            <select aria-label={`Key ${pos}`} value={target} onChange={(e) => set(pos, e.target.value)}>
              <option value="">Not used</option>
              {gone && <option value={target}>{target} {stored[pos]?.name || ""} (switched off or removed: blank for now)</option>}
              {view.options.map((o) => <option key={o.ext} value={o.ext}>{label(o)}</option>)}
            </select>
          </div>
        );
      })}
      {extra.length > 0 && (
        <p className="small muted">
          Also kept for a phone with more keys (this one can't show them):{" "}
          {extra.map(([pos, t]) => `key ${pos}: ${byExt[t] ? label(byExt[t]) : t}`).join(", ")}.{" "}
          <button className="link" onClick={() => setChosen(Object.fromEntries(
            Object.entries(chosen).filter(([pos]) => Number(pos) <= last)))}>Remove them</button>
        </p>
      )}
      {a.show}
      <div className="buttons">
        <Button busy={a.busy} onClick={save}>Save keys</Button>
      </div>
    </div>
  );
}
