import React, { useEffect, useState } from "react";
import { get, post, put } from "./api";
import { Button, useAction } from "./ui";

// The keys on a person's desk phone: key 1 is their own line; each other key
// can watch one of the organisation's extensions (a busy lamp: lit while
// they're on a call, flashing while they ring; press it to call them, or to
// answer their ringing call), a ring group (flashing while one of its calls
// rings, lit while one is answered; press it to call the group, or to answer
// its ringing call: for a receptionist covering a team), or be a speed dial
// to any number, with its own label. Nothing chosen, nothing shown. Kept with
// the extension, so a new phone keeps them.
const label = (o) => `${o.ext} ${o.name}${o.site ? ` - ${o.site}` : ""}`;
const parse = (v) => { const i = (v || "").indexOf(":"); return { kind: v.slice(0, i), target: v.slice(i + 1) }; };
const SPEED = "speed:";

export function DeskKeys({ ext, ownName, noPhone }) {
  const [view, setView] = useState(null);
  const [chosen, setChosen] = useState({}); // position -> "blf:<ext>" | "group:<number>" | "speed:"
  const [speed, setSpeed] = useState({}); // position -> { target, label }, for speed dials
  const a = useAction();
  const s = useAction();

  const take = (v) => {
    setView(v);
    setChosen(Object.fromEntries(v.keys.map((k) => [k.position, k.kind === "speed" ? SPEED : `${k.kind}:${k.target}`])));
    setSpeed(Object.fromEntries(v.keys.filter((k) => k.kind === "speed").map((k) => [k.position, { target: k.target, label: k.name }])));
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
  const known = (v) => {
    const { kind, target } = parse(v);
    return kind === "speed" || (kind === "group" ? byGroup[target] : byExt[target]);
  };
  const describe = (v, pos) => {
    const { kind, target } = parse(v);
    if (kind === "speed") return `speed dial ${speed[pos]?.label || speed[pos]?.target || ""}`;
    if (kind === "group") return `Ring group ${target} ${byGroup[target]?.name || stored[pos]?.name || ""}`;
    return byExt[target] ? label(byExt[target]) : `${target} ${stored[pos]?.name || ""}`;
  };
  const set = (pos, v) => setChosen({ ...chosen, [pos]: v });
  const setDial = (pos, field, value) => setSpeed({ ...speed, [pos]: { ...(speed[pos] || {}), [field]: value } });
  const keysNow = () => Object.entries(chosen).filter(([, v]) => v).map(([pos, v]) => (v === SPEED
    ? { position: Number(pos), kind: "speed", target: (speed[pos]?.target || "").replace(/[\s()-]/g, ""), label: (speed[pos]?.label || "").trim() }
    : { position: Number(pos), ...parse(v) }));
  // what's on screen against what's saved: the phone is only ever sent what's saved
  const sig = (keys) => JSON.stringify(keys.map((k) => [k.position, k.kind, k.target, k.kind === "speed" ? k.label || "" : ""])
    .sort((x, y) => x[0] - y[0]));
  const unsaved = sig(keysNow()) !== sig(view.keys.map((k) => ({ ...k, label: k.kind === "speed" ? k.name : "" })));
  const save = async () => {
    const keys = keysNow();
    const r = await a.run(() => put(`/desk-keys/${ext}`, { keys }),
      "Saved. Press \"Send to phone now\" to see it straight away, or the phone picks it up at its next check (within the hour).");
    if (r) take(r);
  };
  const send = () => s.run(() => post(`/desk-keys/${ext}/send`), (r) => r?.detail || "Sent.");

  return (
    <div className="block">
      <p className="small muted">
        This {view.model} has {view.keys_available} key{view.keys_available === 1 ? "" : "s"} besides its own line
        {view.keys_available > 5 ? " (across its pages of keys)" : ""}. Give a key someone's extension to see when
        they're on a call or ringing: press it to call them, or to answer their call while it rings.
        {(view.groups || []).length > 0 && <> A <strong>ring group</strong> key flashes while a call to the group is
          ringing: press it to answer that call, or, when it's not ringing, to call the group.</>}
        {" "}A <strong>speed dial</strong> calls a number you choose, such as a supplier or a mobile, dialled as you
        would on the keypad.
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
              <option value={SPEED}>Speed dial…</option>
              <optgroup label="Extension">
                {view.options.map((o) => <option key={o.ext} value={`blf:${o.ext}`}>{label(o)}</option>)}
              </optgroup>
              {(view.groups || []).length > 0 && (
                <optgroup label="Ring group">
                  {view.groups.map((g) => <option key={g.number} value={`group:${g.number}`}>Ring group {g.number} {g.name}</option>)}
                </optgroup>
              )}
            </select>
            {v === SPEED && (
              <>
                <input aria-label={`Key ${pos} number`} placeholder="Number" inputMode="tel" maxLength={24} size={14}
                  value={speed[pos]?.target || ""} onChange={(e) => setDial(pos, "target", e.target.value)} />
                <input aria-label={`Key ${pos} label`} placeholder="Label, e.g. Head office" maxLength={20} size={16}
                  value={speed[pos]?.label || ""} onChange={(e) => setDial(pos, "label", e.target.value)} />
              </>
            )}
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
      {s.show}
      {unsaved && <p className="small muted">You have changes that aren't saved yet: save them first, as the phone is
        only sent what's saved.</p>}
      <div className="buttons">
        <Button busy={a.busy} onClick={save}>Save keys</Button>
        <Button busy={s.busy} kind="secondary" disabled={unsaved} onClick={send}
          title={unsaved ? "Save your changes first" : undefined}>Send to phone now</Button>
      </div>
    </div>
  );
}
