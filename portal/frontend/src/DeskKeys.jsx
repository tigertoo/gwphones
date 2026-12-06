import React, { useEffect, useState } from "react";
import { get, put } from "./api";
import { Button, useAction } from "./ui";

// The keys on a person's desk phone. Key 1 is their own line. Any other key
// can be a busy lamp for one of the organisation's extensions (lit while
// they're on a call, flashing while they ring; press it to call them, or to
// answer their call while it rings), or, set by an admin, a shared line
// (Sales, Reception) on the phone: it rings there and calls go out as it.
// Nothing chosen, nothing shown. Kept with the extension, so a new phone
// keeps them. Staff choose busy lamps only, around their admins' lines.
const label = (o) => `${o.ext} ${o.name}${o.site ? ` - ${o.site}` : ""}`;

export function DeskKeys({ ext, ownName, noPhone, admin }) {
  const [view, setView] = useState(null);
  const [chosen, setChosen] = useState({}); // position -> "blf:<ext>" | "line:<ext>"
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
  const byExt = Object.fromEntries(view.options.map((o) => [o.ext, o]));
  const stored = Object.fromEntries(view.keys.map((k) => [k.position, k]));
  const parse = (v) => { const [kind, target] = (v || "").split(":"); return { kind, target }; };
  const extra = Object.entries(chosen).filter(([pos, v]) => Number(pos) > last && v);
  const lineCount = Object.entries(chosen).filter(([pos, v]) => Number(pos) <= last && parse(v).kind === "line").length;
  const shared = view.options.filter((o) => o.shared);
  const set = (pos, v) => setChosen({ ...chosen, [pos]: v });
  const save = async () => {
    const keys = Object.entries(chosen).filter(([, v]) => v).map(([pos, v]) => ({ position: Number(pos), ...parse(v) }))
      .filter((k) => admin || k.kind !== "line"); // staff: their admins' lines stay as they are
    const r = await a.run(() => put(`/desk-keys/${ext}`, { keys }),
      "Saved. The phone picks it up at its next check (within the hour), or straight away when it's restarted.");
    if (r) take(r);
  };
  const describe = (v, pos) => {
    const { kind, target } = parse(v);
    const o = byExt[target];
    return `${kind === "line" ? "Line: " : ""}${o ? label(o) : `${target} ${stored[pos]?.name || ""}`}`;
  };

  return (
    <div className="block">
      <p className="small muted">
        This {view.model} has {view.keys_available} key{view.keys_available === 1 ? "" : "s"} besides its own line
        {view.keys_available > 5 ? " (across its pages of keys)" : ""}. Give a key someone's extension to see when
        they're on a call or ringing: press it to call them, or to answer their call while it rings.
        {admin && shared.length > 0 && <> A <strong>line</strong> puts a shared line on the phone: it rings there, and
          calls made on that key go out as it (this phone takes {view.lines_available} besides its own).</>}
      </p>
      <div className="key-row">
        <span className="key">1</span>
        <span className="grow">{ext} {ownName || ""} <span className="small muted">(this phone's own line)</span></span>
      </div>
      {slots.map((pos) => {
        const v = chosen[pos] || "";
        const { kind, target } = parse(v);
        if (kind === "line" && !admin) {
          return (
            <div key={pos} className="key-row">
              <span className="key">{pos}</span>
              <span className="grow">{describe(v, pos)} <span className="small muted">(set by your admin)</span></span>
            </div>
          );
        }
        const gone = v && !byExt[target];
        return (
          <div key={pos} className="key-row">
            <span className="key">{pos}</span>
            <select aria-label={`Key ${pos}`} value={v} onChange={(e) => set(pos, e.target.value)}>
              <option value="">Not used</option>
              {gone && <option value={v}>{describe(v, pos)} (switched off or removed: blank for now)</option>}
              <optgroup label="Busy lamp">
                {view.options.map((o) => <option key={o.ext} value={`blf:${o.ext}`}>{label(o)}</option>)}
              </optgroup>
              {admin && shared.length > 0 && (
                <optgroup label="Line (a shared line on this phone)">
                  {shared.map((o) => <option key={o.ext} value={`line:${o.ext}`}>Line: {o.ext} {o.name}</option>)}
                </optgroup>
              )}
            </select>
          </div>
        );
      })}
      {admin && lineCount > view.lines_available && (
        <p className="small message message-error">This phone takes {view.lines_available} shared
          line{view.lines_available === 1 ? "" : "s"} besides its own: the others won't show on it.</p>
      )}
      {extra.length > 0 && (
        <p className="small muted">
          Also kept for a phone with more keys (this one can't show them):{" "}
          {extra.map(([pos, v]) => `key ${pos}: ${describe(v, pos)}`).join(", ")}.{" "}
          {admin || extra.every(([, v]) => parse(v).kind !== "line") ? (
            <button className="link" onClick={() => setChosen(Object.fromEntries(
              Object.entries(chosen).filter(([pos, v]) => Number(pos) <= last || (!admin && parse(v).kind === "line"))))}>
              Remove them</button>) : null}
        </p>
      )}
      {a.show}
      <div className="buttons">
        <Button busy={a.busy} onClick={save}>Save keys</Button>
      </div>
    </div>
  );
}
