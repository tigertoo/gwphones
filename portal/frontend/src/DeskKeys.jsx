import React, { useEffect, useState } from "react";
import { get, put } from "./api";
import { Button, useAction } from "./ui";

// The keys on a person's desk phone: key 1 is their own line; each other key
// can watch one of the organisation's extensions (a busy lamp: lit while
// they're on a call, flashing while they ring; press it to call them, or to
// answer their ringing call), or a ring group (flashing while one of its
// calls rings, lit while one is answered; press it to call the group, or to
// answer its ringing call: for a receptionist covering a team). Nothing
// chosen, nothing shown. Kept with the extension, so a new phone keeps them.
const label = (o) => `${o.ext} ${o.name}${o.site ? ` - ${o.site}` : ""}`;
const parse = (v) => { const i = (v || "").indexOf(":"); return { kind: v.slice(0, i), target: v.slice(i + 1) }; };

export function DeskKeys({ ext, ownName, noPhone }) {
  const [view, setView] = useState(null);
  const [chosen, setChosen] = useState({}); // position -> "blf:<ext>" | "group:<number>"
  const a = useAction();

  const take = (v) => {
    setView(v);
    setChosen(Object.fromEntries(v.keys.map((k) => [k.position, `${k.kind}:${k.target}`])));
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
  const extra = Object.entries(chosen).filter(([pos, v]) => Number(pos) > last && v);
  const byExt = Object.fromEntries(view.options.map((o) => [o.ext, o]));
  const byGroup = Object.fromEntries((view.groups || []).map((g) => [g.number, g]));
  const stored = Object.fromEntries(view.keys.map((k) => [k.position, k]));
  const known = (v) => { const { kind, target } = parse(v); return kind === "group" ? byGroup[target] : byExt[target]; };
  const describe = (v, pos) => {
    const { kind, target } = parse(v);
    if (kind === "group") return `Ring group ${target} ${byGroup[target]?.name || stored[pos]?.name || ""}`;
    return byExt[target] ? label(byExt[target]) : `${target} ${stored[pos]?.name || ""}`;
  };
  const set = (pos, v) => setChosen({ ...chosen, [pos]: v });
  const save = async () => {
    const keys = Object.entries(chosen).filter(([, v]) => v).map(([pos, v]) => ({ position: Number(pos), ...parse(v) }));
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
        {(view.groups || []).length > 0 && <> A <strong>ring group</strong> key flashes while a call to the group is
          ringing: press it to answer that call, or, when it's not ringing, to call the group.</>}
      </p>
      <div className="key-row">
        <span className="key">1</span>
        <span className="grow">{ext} {ownName || ""} <span className="small muted">(this phone's own line)</span></span>
      </div>
      {slots.map((pos) => {
        const v = chosen[pos] || "";
        return (
          <div key={pos} className="key-row">
            <span className="key">{pos}</span>
            <select aria-label={`Key ${pos}`} value={v} onChange={(e) => set(pos, e.target.value)}>
              <option value="">Not used</option>
              {v && !known(v) && <option value={v}>{describe(v, pos)} (switched off or removed: blank for now)</option>}
              <optgroup label="Extension">
                {view.options.map((o) => <option key={o.ext} value={`blf:${o.ext}`}>{label(o)}</option>)}
              </optgroup>
              {(view.groups || []).length > 0 && (
                <optgroup label="Ring group">
                  {view.groups.map((g) => <option key={g.number} value={`group:${g.number}`}>Ring group {g.number} {g.name}</option>)}
                </optgroup>
              )}
            </select>
          </div>
        );
      })}
      {extra.length > 0 && (
        <p className="small muted">
          Also kept for a phone with more keys (this one can't show them):{" "}
          {extra.map(([pos, v]) => `key ${pos}: ${describe(v, pos)}`).join(", ")}.{" "}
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
