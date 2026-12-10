import React, { useEffect, useState, useCallback } from "react";
import BillingPanel from "./BillingPanel";
import TenantsSection from "./TenantsSection";
import { chooseTenant, forgetTenant, setShownTenant, tenantHeaders } from "./pbxTenant";
import IvrSection, { TargetSelect, describeTarget } from "./IvrSection";
import HoursSection from "./HoursSection";
import RecordingsSection from "./RecordingsSection";
import SaveToast, { busyText } from "./SaveToast";

// Phone System tab: manages the Asterisk PBX on this VPS through the
// dashboard's own /api/pbx/* endpoints (see backend/pbx.py). Every save is
// applied to Asterisk straight away; calls in progress are not dropped.

const SECTIONS = [
  { key: "status", label: "Status" },
  { key: "call", label: "Click to Call" },
  { key: "links", label: "Call Links" },
  { key: "extensions", label: "Extensions" },
  { key: "desk", label: "Desk Phones" },
  { key: "trunks", label: "Trunks & Outbound" },
  { key: "inbound", label: "Inbound & Ring Groups" },
  { key: "ivr", label: "IVR Menus" },
  { key: "hours", label: "Business Hours" },
  { key: "recordings", label: "Recordings" },
  { key: "billing", label: "Billing" },
  { key: "tenants", label: "Tenants" },
];
const STATUS_POLL_MS = 5000;

function statusLevel(status) {
  if (status === "Avail" || status === "Reachable" || status === "NonQual") return "ok";
  if (status === "Unavail" || status === "Unreachable") return "critical";
  return "warning";
}

function StatusDot({ status, title }) {
  return <span className={`vital-dot vital-dot-${statusLevel(status)} pbx-dot`} title={title || status} />;
}

function formatDuration(s) {
  const m = Math.floor(s / 60);
  return `${m}:${String(s % 60).padStart(2, "0")}`;
}

function Result({ result }) {
  if (!result) return null;
  return (
    <div className={`ticket-action-result ticket-action-result-${result.ok ? "success" : "error"} pbx-result`}>
      {result.text}
    </div>
  );
}

export default function PbxPanel({ apiBase, callNumber }) {
  const [section, setSection] = useState(callNumber ? "call" : "status");
  useEffect(() => { if (callNumber) setSection("call"); }, [callNumber]);
  const [config, setConfig] = useState(null);
  const [status, setStatus] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [result, setResult] = useState(null); // { ok, text } from the last save
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState(null); // see SaveToast
  const closeToast = useCallback(() => setToast(null), []);

  const loadConfig = useCallback(async () => {
    try {
      let res = await fetch(`${apiBase}/api/pbx/config`);
      if (res.status === 400) {
        // The tenant chosen is gone: back to the main tenant.
        forgetTenant();
        res = await fetch(`${apiBase}/api/pbx/config`);
      }
      if (!res.ok) throw new Error();
      const data = await res.json();
      setShownTenant(data.tenant.id); // what every save from here says it's for
      setConfig(data);
      setLoadError(null);
    } catch {
      setLoadError("Couldn't load the phone system settings. Check the dashboard service is running.");
    }
  }, [apiBase]);

  const loadStatus = useCallback(async () => {
    try {
      const res = await fetch(`${apiBase}/api/pbx/status`);
      if (res.ok) setStatus(await res.json());
    } catch {
      /* status is best-effort; the config error above covers a dead API */
    }
  }, [apiBase]);

  useEffect(() => {
    loadConfig();
    loadStatus();
    const t = setInterval(loadStatus, STATUS_POLL_MS);
    return () => clearInterval(t);
  }, [loadConfig, loadStatus]);

  // Every change goes through here: send, show the apply result, reload.
  const send = async (method, path, body, successText) => {
    setBusy(true);
    // Every change here is applied to Asterisk straight away (a reload).
    setToast({ busy: true, text: busyText(method, path, [
      [/reset-password$/, "Setting a new password and applying it…"],
      [/reset-voicemail-pin$/, "Setting a new voicemail PIN…"],
      [/\/voicemail-pin$/, "Saving the PIN…"],
      [/^\/apply$/, "Applying to the phone system…"],
      [/^\/desk-keys\/.*\/send$/, "Sending to the phone…"],
      [/^\/desk-keys/, "Saving the keys…"],
      [/^\/desk-phones/, method === "DELETE" ? "Removing the phone…" : "Saving the desk phone…"],
      [/^\/click-to-call$/, "Ringing your extension…"],
      [/^\/call-links/, method === "DELETE" ? "Deleting the link…" : "Saving the link and applying…"],
      [/\/greeting$/, method === "DELETE" ? "Removing the greeting…" : "Sending the greeting…"],
      [/\/override$/, "Switching and applying…"],
      [/^\/recordings\/start$/, "Starting the recording…"],
      [/^\/recordings\/file\//, "Deleting the recording…"],
      [/\/recording$/, "Saving and applying…"],
    ]).replace(/^Saving…$/, "Saving and applying to the phone system…").replace(/^Deleting…$/, "Deleting and applying…") });
    try {
      // Bytes (an IVR greeting) go as they are, anything else as JSON.
      const raw = body instanceof Uint8Array;
      const res = await fetch(`${apiBase}/api/pbx${path}`, {
        method,
        headers: { "Content-Type": raw ? "application/octet-stream" : "application/json", ...tenantHeaders() },
        body: raw ? body : body ? JSON.stringify(body) : undefined,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const text = typeof data.detail === "string" ? data.detail : "Something went wrong.";
        setResult({ ok: false, text });
        setToast({ ok: false, text });
        return null;
      }
      const applied = data.ok !== false;
      // applied, but with something to say (a reload that didn't take, a missing include): shown, not dropped
      const notes = (data.messages || []).filter((m) => m !== "Saved and applied.");
      const outcome = { ok: applied, text: applied ? [successText || "Saved and applied.", ...notes].join(" ")
        : (data.messages || []).join(" ") };
      setResult(outcome);
      setToast(outcome);
      await loadConfig();
      loadStatus();
      return data;
    } catch {
      setResult({ ok: false, text: "Connection error. Please try again." });
      setToast({ ok: false, text: "Connection error. Please try again." });
      return null;
    } finally {
      setBusy(false);
    }
  };

  if (loadError) return <section className="panel"><div className="admin-dash-error">{loadError}</div></section>;
  if (!config) return <section className="panel"><p className="panel-empty">Loading…</p></section>;

  const props = { config, status, send, busy, apiBase, reload: loadConfig };
  const switchTo = (id) => {
    chooseTenant(id);
    setResult(null);
    setConfig(null);
    setStatus(null);
    loadConfig();
    loadStatus();
  };

  return (
    <div className="pbx">
      <div className="idea-form-row pbx-tenant-bar">
        <label className="idea-field">
          Tenant
          <select className="idea-select" value={config.tenant.id} disabled={busy}
            onChange={(e) => switchTo(e.target.value)}>
            {config.tenants.map((t) => (
              <option key={t.id} value={t.id}>{t.code} · {t.name}{t.status === "active" ? "" : " (suspended)"}</option>
            ))}
          </select>
        </label>
        {!config.tenant.main && (
          <span className="pbx-tenant-flag">
            Working on {config.tenant.name} ({config.tenant.code}): every page here is theirs
          </span>
        )}
      </div>
      <div className="ticket-tabs pbx-sections">
        {SECTIONS.map((s) => (
          <button
            key={s.key}
            onClick={() => { setSection(s.key); setResult(null); }}
            className={`ticket-tab-btn ${section === s.key ? "ticket-tab-btn-active" : ""}`}
          >
            {s.label}
          </button>
        ))}
      </div>

      <Result result={result} />
      <SaveToast toast={toast} onClose={closeToast} />

      {section === "status" && <StatusSection {...props} />}
      {section === "call" && <ClickToCallSection {...props} initialNumber={callNumber} />}
      {section === "links" && <CallLinksSection {...props} />}
      {section === "extensions" && <ExtensionsSection {...props} />}
      {section === "desk" && <DeskPhonesSection {...props} />}
      {section === "trunks" && <TrunksSection {...props} />}
      {section === "inbound" && <InboundSection {...props} />}
      {section === "ivr" && <IvrSection {...props} />}
      {section === "hours" && <HoursSection {...props} />}
      {section === "recordings" && <RecordingsSection {...props} />}
      {section === "billing" && <BillingPanel apiBase={apiBase} />}
      {section === "tenants" && <TenantsSection {...props} switchTo={switchTo} />}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Status
// ---------------------------------------------------------------------------

const KIND_NAMES = { mobile: "mobiles", landline: "landlines", freephone: "freephone", international: "international" };

function StatusSection({ config, status, send, busy }) {
  if (!status) return <section className="panel"><p className="panel-empty">Checking Asterisk…</p></section>;
  if (!status.asterisk_running) {
    return (
      <section className="panel">
        <div className="admin-dash-error pbx-flush">
          Asterisk isn't responding. On the VPS, check it with <code>sudo systemctl status asterisk</code>
          {status.unapplied?.count > 0 && ` ${status.unapplied.count} saved change${status.unapplied.count === 1 ? " is" : "s are"} waiting: `
            + "they're applied by themselves once it's back."}
        </div>
      </section>
    );
  }

  const exts = config.extensions.filter((e) => e.enabled);
  const registered = exts.filter((e) => status.extensions[e.ext]?.status === "Avail");
  const { settings, trunks } = config;
  const enabledOrder = settings.trunk_order.filter((t) => settings.trunks_enabled[t]);
  // Per trunk: the kinds of number it's tried first for, and those it's the fallback for.
  const roles = (key) => {
    const r = { first: [], fallback: [] };
    for (const kind of Object.keys(config.number_types)) {
      const route = settings.routes[kind];
      const used = route === "default" ? enabledOrder : enabledOrder.filter((t) => t === route);
      const i = used.indexOf(key);
      if (i === 0) r.first.push(KIND_NAMES[kind]);
      else if (i > 0) r.fallback.push(KIND_NAMES[kind]);
    }
    return r;
  };

  return (
    <>
      {status.unapplied?.count > 0 ? (
        <div className="admin-dash-error">
          <strong>{status.unapplied.count} change{status.unapplied.count === 1 ? "" : "s"} saved but not live in Asterisk
            {" "}since {new Date(status.unapplied.since).toLocaleString()}.</strong>{" "}
          Retrying by itself{status.unapplied.next_retry ? ` (next at ${new Date(status.unapplied.next_retry).toLocaleTimeString()})` : ""}
          {status.unapplied.alerted ? "; the operator alert has gone out." : "."}
          <ul className="pbx-unapplied">
            {status.unapplied.changes.map((c, i) => (
              <li key={i}>{new Date(c.at).toLocaleString()}: {c.reason}
                {c.tenant ? ` (${c.tenant}${c.by !== "console" ? `, by ${c.by}` : ""})` : ""}</li>
            ))}
          </ul>
          Last error: {status.unapplied.changes[status.unapplied.changes.length - 1]?.messages}{" "}
          <button className="ticket-action-btn" disabled={busy}
            onClick={() => send("POST", "/apply", null, "Applied: everything saved is live.")}>Apply now</button>
        </div>
      ) : status.last_apply?.ok === false && (
        <div className="admin-dash-error">Last change wasn't applied: {status.last_apply.messages.join(" ")}</div>
      )}

      <section className="pbx-trunk-grid">
        {settings.trunk_order.map((key) => {
          const s = status.trunks[key] || {};
          const { first, fallback } = roles(key);
          return (
            <div key={key} className={`vital-card vital-${statusLevel(s.status)}`}>
              <div className="vital-card-top">
                <span className="vital-label">{trunks[key].label}</span>
                <StatusDot status={s.status} />
              </div>
              <div className="pbx-trunk-status">{s.status === "Avail" ? "Reachable" : s.status || "Unknown"}</div>
              <div className="vital-detail">
                {trunks[key].host}
                {s.rtt_ms != null && ` · ${s.rtt_ms} ms`}
              </div>
              <div className="vital-detail">
                Calls now: {status.channels.filter((c) => c.channel.startsWith(`PJSIP/${key}-`)).length}
                {settings.trunk_max?.[key] ? ` of ${settings.trunk_max[key]}` : ""}
              </div>
              {!settings.trunks_enabled[key] ? (
                <div className="vital-detail">Outbound: off</div>
              ) : !first.length && !fallback.length ? (
                <div className="vital-detail">Outbound: not used for any calls</div>
              ) : (
                <>
                  {first.length > 0 && <div className="vital-detail">Main route: {first.join(", ")}</div>}
                  {fallback.length > 0 && <div className="vital-detail">Fallback: {fallback.join(", ")}</div>}
                </>
              )}
            </div>
          );
        })}
        <div className="vital-card vital-ok">
          <div className="vital-card-top"><span className="vital-label">Phones registered</span></div>
          <div className="vital-number">
            {registered.length}<span className="vital-unit"> / {exts.length}</span>
          </div>
          <div className="vital-detail">{status.channels.length} active call leg{status.channels.length === 1 ? "" : "s"}</div>
          <div className="vital-detail">{(status.version || "").split("~")[0].replace(/ built by.*/, "")}</div>
        </div>
      </section>

      <section className="panel pbx-gap">
        <h2>Active calls</h2>
        {status.channels.length === 0 ? (
          <p className="panel-empty">No calls in progress.</p>
        ) : (
          <table className="users-table">
            <thead>
              <tr><th>Channel</th><th>Caller</th><th>Dialled</th><th>State</th><th>Duration</th><th>Recording</th></tr>
            </thead>
            <tbody>
              {status.channels.map((c) => (
                <tr key={c.channel}>
                  <td>{c.channel}</td>
                  <td>{c.caller_id || "—"}</td>
                  <td>{c.exten || "—"}</td>
                  <td>{c.state}</td>
                  <td>{formatDuration(c.duration_seconds)}</td>
                  <td>
                    {c.recording ? <span className="pbx-chip pbx-recording">● Recording</span>
                      : c.recordable ? (
                        <button className="ticket-action-btn" disabled={busy}
                          title="Records from now on. The other person isn't told automatically."
                          onClick={() => send("POST", "/recordings/start", { channel: c.channel }, "Recording this call from now on.")}
                        >Record</button>
                      ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="panel pbx-gap">
        <h2>Phones</h2>
        <table className="users-table">
          <thead>
            <tr><th>Ext</th><th>Name</th><th>Status</th><th>From</th><th>Latency</th></tr>
          </thead>
          <tbody>
            {exts.map((e) => {
              const s = status.extensions[e.ext];
              return (
                <tr key={e.ext}>
                  <td>{e.ext}</td>
                  <td>{e.name}</td>
                  <td>
                    <StatusDot status={s?.status || "Unavail"} />{" "}
                    {!s ? "Not registered" : s.status === "Avail" ? "Registered" : s.status === "Unavail" ? "Not responding" : s.status}
                    {(status.devices?.[e.ext] || []).map((d, i) => (
                      <div key={i} className="pbx-hint">
                        <StatusDot status={d.online ? "Avail" : "Unavail"} /> {d.label}
                        {d.address ? ` · ${d.address}` : ""}{d.rtt_ms != null ? ` · ${d.rtt_ms} ms` : ""}
                        {d.mac ? ` · MAC ${d.mac}` : ""}
                        {d.lan_ip ? <> · office <a href={`http://${d.lan_ip}`} target="_blank" rel="noreferrer">{d.lan_ip}</a></> : ""}
                        {d.user_agent ? <span title={d.user_agent}> ⓘ</span> : null}
                      </div>
                    ))}
                  </td>
                  <td>{s?.address || "—"}</td>
                  <td>{s?.rtt_ms != null ? `${s.rtt_ms} ms` : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>

      <section className="panel pbx-gap">
        <div className="idea-form-row">
          <button className="ticket-action-btn" disabled={busy}
            onClick={() => send("POST", "/apply", null, "Rewritten from the dashboard's settings and reloaded.")}>
            Re-apply to Asterisk</button>
          <span className="pbx-hint">
            Rewrites Asterisk's config from the dashboard and reloads it, changing nothing: for example after editing
            pjsip.conf by hand.{status.last_apply?.at ? ` Last applied ${new Date(status.last_apply.at).toLocaleString()}.` : ""}
          </span>
        </div>
      </section>
    </>
  );
}

// ---------------------------------------------------------------------------
// Extensions
// ---------------------------------------------------------------------------

function CopyField({ label, value }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="pbx-cred-row">
      <span className="pbx-cred-label">{label}</span>
      <code className="pbx-cred-value">{value || "—"}</code>
      {value && (
        <button
          className="ticket-action-btn"
          onClick={async () => {
            try { await navigator.clipboard.writeText(value); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* no clipboard */ }
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      )}
    </div>
  );
}

const SETUP_APPS = {
  groundwire: {
    label: "Groundwire",
    how: "Install Groundwire, then scan this with the iPhone's Camera app and tap the link.",
  },
  linphone: {
    label: "Linphone",
    how: "Install Linphone, tap \u201cScan QR code\u201d on its setup screen and scan this from there, not with the Camera app. Linphone won't ring while it's closed: it can't get push notifications from this server.",
  },
};

function SetupQr({ ext, savedEmail, apiBase, reload }) {
  const [link, setLink] = useState(null); // { app, url, expires_at, qr }
  const [error, setError] = useState("");
  const [mail, setMail] = useState({ to: savedEmail || "", apps: ["groundwire"] });
  const [mailResult, setMailResult] = useState(null); // { ok, text }
  const [sending, setSending] = useState(false);

  const email = async (ev) => {
    ev.preventDefault();
    setSending(true);
    setMailResult(null);
    const res = await fetch(`${apiBase}/api/pbx/extensions/${ext}/email-setup`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...tenantHeaders() },
      body: JSON.stringify(mail),
    });
    const data = await res.json().catch(() => ({}));
    setSending(false);
    setMailResult(res.ok ? { ok: true, text: data.messages?.join(" ") } : { ok: false, text: data.detail || "Email not sent." });
    if (res.ok) reload(); // so the address is offered next time
  };

  const make = async (app) => {
    setError("");
    const res = await fetch(`${apiBase}/api/pbx/extensions/${ext}/setup-link`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...tenantHeaders() },
      body: JSON.stringify({ app }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok) setLink({ app, ...data });
    else setError(data.detail || "Couldn't make a setup link.");
  };

  return (
    <div className="pbx-qr">
      {Object.entries(SETUP_APPS).map(([app, { label }]) => (
        <button
          key={app}
          className={`ticket-action-btn${app === "groundwire" ? " ticket-action-btn-primary" : ""}`}
          onClick={() => make(app)}
        >
          {link?.app === app ? `New QR code for ${label}` : `QR code for ${label}`}
        </button>
      ))}
      {error && <p className="pbx-hint">{error}</p>}
      {link && (
        <>
          <img className="pbx-qr-img" src={link.qr} alt={`${SETUP_APPS[link.app].label} setup QR code for extension ${ext}`} />
          <p className="pbx-hint">
            <b>{SETUP_APPS[link.app].label}:</b> {SETUP_APPS[link.app].how}{" "}
            It works once, until {new Date(link.expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.
            A new password cancels it.
          </p>
        </>
      )}
      <form className="idea-form-row pbx-gap" onSubmit={email}>
        <input
          className="idea-input"
          type="email"
          placeholder="Client's email address"
          value={mail.to}
          onChange={(e) => setMail({ ...mail, to: e.target.value })}
        />
        {Object.entries(SETUP_APPS).map(([app, { label }]) => (
          <label key={app} className="pbx-toggle">
            <input
              type="checkbox"
              checked={mail.apps.includes(app)}
              onChange={(e) => setMail({
                ...mail,
                apps: e.target.checked ? [...mail.apps, app] : mail.apps.filter((a) => a !== app),
              })}
            />
            {label}
          </label>
        ))}
        <button className="ticket-action-btn" disabled={sending || !mail.to.trim() || !mail.apps.length}>
          {sending ? "Sending…" : "Email setup"}
        </button>
      </form>
      <p className="pbx-hint">
        The email has a link to tap on the iPhone and QR codes for reading it on a computer, plus the voicemail PIN.
        The link works once, for 72 hours.
      </p>
      {mailResult && (
        <div className={`ticket-action-result ${mailResult.ok ? "" : "ticket-action-result-error"}`}>{mailResult.text}</div>
      )}
    </div>
  );
}

function VoicemailEmail({ ext, current, send, busy }) {
  const [value, setValue] = useState(current || "");
  useEffect(() => setValue(current || ""), [current]);
  const save = (ev) => {
    ev.preventDefault();
    send("PUT", `/extensions/${ext}/voicemail-email`, { email: value.trim() },
      value.trim() ? `New voicemails for ${ext} will be emailed to ${value.trim()}.` : `Voicemails for ${ext} won't be emailed.`);
  };
  return (
    <form className="idea-form-row pbx-gap" onSubmit={save}>
      <input
        className="idea-input"
        type="email"
        placeholder="Email new voicemails to (optional)"
        value={value}
        onChange={(e) => setValue(e.target.value)}
      />
      <button className="ticket-action-btn" disabled={busy || value.trim() === (current || "")}>Save</button>
      <span className="pbx-hint">With the recording attached. Leave blank to turn off.</span>
    </form>
  );
}

// The PIN its user would choose (the same rules as the portal and the
// phone's menu, checked by gwphones), and *97 without it from its own phones.
function VoicemailAccess({ ext, nopin, send, busy, onPin }) {
  const [pin, setPin] = useState("");
  const save = async (ev) => {
    ev.preventDefault();
    if (await send("PUT", `/extensions/${ext}/voicemail-pin`, { pin }, `Voicemail PIN for ${ext} saved.`)) {
      setPin("");
      onPin();
    }
  };
  return (
    <>
      <form className="idea-form-row pbx-gap" onSubmit={save}>
        <input className="idea-input pbx-num-input" type="password" inputMode="numeric" autoComplete="new-password"
          placeholder="Choose a PIN" maxLength={8} value={pin} aria-label="Choose a voicemail PIN"
          onChange={(e) => setPin(e.target.value.replace(/\D/g, ""))} />
        <button className="ticket-action-btn" disabled={busy || pin.length < 4}>Save PIN</button>
        <span className="pbx-hint">4 to 8 digits; not 1234, repeats like 1111, or the extension number.</span>
      </form>
      <label className="pbx-toggle pbx-gap">
        <input type="checkbox" checked={!!nopin} disabled={busy}
          onChange={(ev) => send("PUT", `/extensions/${ext}/voicemail-nopin`, { on: ev.target.checked },
            ev.target.checked ? `*97 from ${ext}'s own phones goes straight in.` : `*97 from ${ext} asks for the PIN again.`)} />
        Voicemail without the PIN from its own phones (*97). Anywhere else still asks; anyone holding one of its
        unlocked phones (apps too) could hear its messages.
      </label>
    </>
  );
}

// Sites (offices) of the tenant: each its own number (calls out and 112/999
// of its extensions without their own) and optionally a block of numbers.
function ConsoleSites({ sites, limits, dids, defaultCid, send, busy }) {
  const empty = { name: "", number: "", ext_min: "", ext_max: "" };
  const [f, setF] = useState(null);
  const body = () => ({ name: f.name, number: f.number, ext_min: f.ext_min === "" ? null : Number(f.ext_min),
    ext_max: f.ext_max === "" ? null : Number(f.ext_max) });
  return (
    <details className="pbx-gap" open={sites.length > 0}>
      <summary className="pbx-hint">Sites{sites.length ? ` (${sites.length})` : ""}: offices with their own number and extension block</summary>
      {sites.length > 0 && (
        <table className="users-table">
          <thead><tr><th>Site</th><th>Number</th><th>Extensions</th><th></th></tr></thead>
          <tbody>
            {sites.map((x) => (
              <tr key={x.id}>
                <td>{x.name}</td>
                <td>{x.number || <span className="pbx-hint">main ({defaultCid || "—"})</span>}</td>
                <td>{x.ext_min != null ? `${x.ext_min}–${x.ext_max}` : <span className="pbx-hint">any</span>} · {x.extensions}</td>
                <td className="pbx-actions">
                  <button className="ticket-action-btn" onClick={() => setF({ id: x.id, name: x.name, number: x.number,
                    ext_min: x.ext_min ?? "", ext_max: x.ext_max ?? "" })}>Edit</button>
                  <button className="ticket-action-btn idea-delete-btn" disabled={busy || x.extensions > 0}
                    title={x.extensions ? "Move its extensions first" : ""}
                    onClick={() => window.confirm(`Remove the site ${x.name}?`) && send("DELETE", `/sites/${x.id}`, null, `${x.name} removed.`)}>Remove</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {f ? (
        <form className="idea-form-row pbx-gap" onSubmit={async (ev) => {
          ev.preventDefault();
          if (await send(f.id ? "PUT" : "POST", f.id ? `/sites/${f.id}` : "/sites", body(), "Site saved.")) setF(null);
        }}>
          <input className="idea-input pbx-name-input" placeholder="Name, e.g. Dublin" maxLength={40} value={f.name}
            onChange={(e) => setF({ ...f, name: e.target.value })} />
          <input className="idea-input" placeholder="Its number (one of the tenant's)" list="pbx-site-dids" value={f.number}
            onChange={(e) => setF({ ...f, number: e.target.value })} />
          <input className="idea-input pbx-num-input" placeholder={`From ${limits.ext_min}`} value={f.ext_min}
            onChange={(e) => setF({ ...f, ext_min: e.target.value })} />
          <input className="idea-input pbx-num-input" placeholder={`To ${limits.ext_max}`} value={f.ext_max}
            onChange={(e) => setF({ ...f, ext_max: e.target.value })} />
          <button className="ticket-action-btn ticket-action-btn-primary" disabled={busy || !f.name.trim()}>Save</button>
          <button type="button" className="ticket-action-btn" onClick={() => setF(null)}>Cancel</button>
          <datalist id="pbx-site-dids">{dids.map((d) => <option key={d} value={d} />)}</datalist>
        </form>
      ) : <button className="ticket-action-btn pbx-gap" onClick={() => setF(empty)}>Add a site</button>}
      <p className="pbx-hint">A site's number is what its extensions show on calls out without their own, and what 112/999 shows: keep it the one registered to that site's address. *8 answers only phones of the same site.</p>
    </details>
  );
}

// A desk phone and the apps on one extension (up to 4 at once): how a call rings them.
const RING_MODES = [
  ["all", "Ring all its phones at once"],
  ["desk_first", "Desk phone first, then the apps too (after 10 s)"],
  ["backup", "Apps only when the desk phone isn't connected"],
];

function RingMode({ ext, current, send, busy }) {
  const [value, setValue] = useState(current || "all");
  useEffect(() => setValue(current || "all"), [current]);
  return (
    <form className="idea-form-row pbx-gap" onSubmit={(ev) => {
      ev.preventDefault();
      send("PUT", `/extensions/${ext}/ring-mode`, { mode: value }, `Extension ${ext}: ${RING_MODES.find((m) => m[0] === value)[1].toLowerCase()}.`);
    }}>
      <select className="idea-input" value={value} onChange={(e) => setValue(e.target.value)} aria-label="When a call comes in">
        {RING_MODES.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
      </select>
      <button className="ticket-action-btn" disabled={busy || value === (current || "all")}>Save</button>
      <span className="pbx-hint">A desk phone and the apps can be set up on this extension together. The first one answered takes the call. *11 on one of them takes over the call from the other.</span>
    </form>
  );
}

function OutboundCid({ ext, current, fallback, dids, send, busy }) {
  const [value, setValue] = useState(current || "");
  useEffect(() => setValue(current || ""), [current]);
  const clean = value.replace(/\s/g, "");
  const save = (ev) => {
    ev.preventDefault();
    send("PUT", `/extensions/${ext}/outbound-cid`, { outbound_cid: clean },
      clean ? `Calls from ${ext} will show ${clean}.` : `Calls from ${ext} will show the default caller ID.`);
  };
  return (
    <form className="idea-form-row pbx-gap" onSubmit={save}>
      <input
        className="idea-input"
        placeholder={fallback ? `Caller ID (default ${fallback})` : "Caller ID (optional)"}
        list="pbx-dids"
        value={value}
        onChange={(e) => setValue(e.target.value)}
      />
      <datalist id="pbx-dids">
        {dids.map((d) => <option key={d} value={d} />)}
      </datalist>
      <button className="ticket-action-btn" disabled={busy || clean === (current || "")}>Save</button>
      <span className="pbx-hint">Shown to people this extension calls, e.g. a company number or the user's mobile so calls come back to them. Leave blank for the default. A number outside Ireland in full, e.g. +61 2 9123 4567: one starting with 0 is taken as Irish.</span>
    </form>
  );
}

const FORWARD_FIELDS = [
  ["always", "Forward all calls to"],
  ["busy", "When busy, forward to"],
  ["no_answer", "When not answered or offline, forward to"],
];
const NO_FORWARDING = { dnd: false, always: "", busy: "", no_answer: "" };

function Forwarding({ ext, current, available, send, busy, reload }) {
  const saved = current || NO_FORWARDING;
  const [form, setForm] = useState(saved);
  useEffect(() => setForm(current || NO_FORWARDING), [current]);
  const changed = FORWARD_FIELDS.some(([k]) => form[k].trim() !== saved[k]) || form.dnd !== saved.dnd;
  const save = async (ev) => {
    ev.preventDefault();
    if (await send("PUT", `/extensions/${ext}/forwarding`, form, `Call forwarding for ${ext} saved.`)) reload();
  };
  if (!available) return <p className="pbx-hint">Call forwarding: Asterisk isn't answering, so it can't be shown.</p>;
  return (
    <form className="pbx-forwarding" onSubmit={save}>
      <div className="ticket-action-label">Call forwarding and do not disturb (also set from the phone, see feature codes)</div>
      <label className="pbx-toggle">
        <input type="checkbox" checked={form.dnd} onChange={(e) => setForm({ ...form, dnd: e.target.checked })} />
        Do not disturb: callers get voicemail (or the busy forward), and ring groups skip {ext}
      </label>
      {FORWARD_FIELDS.map(([k, label]) => (
        <label key={k} className="pbx-field">
          <span>{label}</span>
          <input
            className="idea-input"
            placeholder="Extension or Irish number, e.g. 202 or 087 123 4567"
            value={form[k]}
            onChange={(e) => setForm({ ...form, [k]: e.target.value })}
          />
        </label>
      ))}
      <button className="ticket-action-btn" disabled={busy || !changed}>Save forwarding</button>
      <span className="pbx-hint"> Only extensions and Irish landlines and mobiles. Calls to outside numbers use the price cap and are billed to {ext}.</span>
    </form>
  );
}

function forwardingBadge(f) {
  if (!f) return null;
  if (f.dnd) return "Do not disturb";
  if (f.always) return `Forwarded to ${f.always}`;
  const parts = [f.busy && `busy → ${f.busy}`, f.no_answer && `no answer → ${f.no_answer}`].filter(Boolean);
  return parts.length ? `Forwards ${parts.join(", ")}` : null;
}

function ExtensionsSection({ config, status, send, busy, apiBase, reload }) {
  const [draft, setDraft] = useState({ ext: "", name: "", site_id: "" });
  const sites = config.sites || [];
  const siteName = (id) => sites.find((x) => x.id === id)?.name;
  const [editing, setEditing] = useState(null); // { ext, name }
  const [creds, setCreds] = useState(null); // { ext, ...credentials }
  const [forwarding, setForwarding] = useState({ available: true, extensions: {} });
  const { limits } = config;

  const loadForwarding = useCallback(async () => {
    try {
      const res = await fetch(`${apiBase}/api/pbx/forwarding`);
      if (res.ok) setForwarding(await res.json());
    } catch { /* shown as unavailable on the next try */ }
  }, [apiBase]);
  useEffect(() => { loadForwarding(); }, [loadForwarding, config]);

  const add = async (e) => {
    e.preventDefault();
    const data = await send("POST", "/extensions", { ext: draft.ext.trim() || null, name: draft.name,
      site_id: draft.site_id ? Number(draft.site_id) : null }, "Extension created.");
    if (data) {
      setDraft({ ext: "", name: "", site_id: "" });
      showCreds(data.ext);
    }
  };

  const showCreds = async (ext) => {
    if (creds?.ext === ext) return setCreds(null);
    const res = await fetch(`${apiBase}/api/pbx/extensions/${ext}/credentials`);
    if (res.ok) setCreds({ ext, ...(await res.json()) });
  };

  return (
    <section className="panel">
      <h2>Extensions</h2>
      <label className="pbx-toggle pbx-gap">
        <input
          type="checkbox"
          checked={config.settings.video}
          disabled={busy}
          onChange={(ev) => send("PUT", "/settings", { ...config.settings, video: ev.target.checked },
            ev.target.checked ? "Video calls between extensions turned on." : "Video calls turned off: calls are audio only.")}
        />
        Video calls between extensions
      </label>
      <span className="pbx-hint"> Groundwire and Linphone (VP8/H.264). Calls to and from outside numbers stay audio only.</span>
      <details className="pbx-gap">
        <summary className="pbx-hint">Feature codes for the phones</summary>
        <table className="users-table">
          <tbody>
            <tr><td><code>*78</code> / <code>*79</code></td><td>Do not disturb on / off</td></tr>
            <tr><td><code>*72</code>number / <code>*73</code></td><td>Forward all calls / stop</td></tr>
            <tr><td><code>*90</code>number / <code>*91</code></td><td>Forward when busy / stop</td></tr>
            <tr><td><code>*52</code>number / <code>*53</code></td><td>Forward when not answered or offline / stop</td></tr>
            <tr><td><code>*8</code></td><td>Answer any ringing extension (of the same site, where there are sites)</td></tr>
            <tr><td><code>**</code>ext, e.g. <code>**202</code></td><td>Answer that extension's ringing call</td></tr>
            <tr><td><code>*11</code></td><td>Take over this extension's call from its other phone (desk phone to app, or back)</td></tr>
            <tr><td><code>*97</code> / <code>*98</code></td><td>Your voicemail / any mailbox</td></tr>
            <tr><td><code>700</code></td><td>Park a call: transfer it to 700 and note the slot read out (701–720)</td></tr>
            <tr><td><code>701</code>–<code>720</code></td><td>Pick up the call parked in that slot</td></tr>
          </tbody>
        </table>
        <p className="pbx-hint">Forward to an extension or an Irish number in national format, e.g. *720871234567.
          Transfers use the app's or phone's own transfer button. A parked call nobody picks up rings the phone that
          parked it again after 45 seconds. Add 701, 702… as Quick Dials (BLF) in Groundwire to see which slots are in use.</p>
      </details>
      <ConsoleSites sites={sites} limits={limits} dids={config.inbound_routes.map((r) => r.did)}
        defaultCid={config.settings.outbound_cid} send={send} busy={busy} />
      <form className="idea-form-row pbx-add-row" onSubmit={add}>
        <input
          className="idea-input pbx-num-input"
          placeholder="Number"
          inputMode="numeric"
          title={`Leave blank for the next free number (${limits.ext_min}-${limits.ext_max})`}
          value={draft.ext}
          onChange={(e) => setDraft({ ...draft, ext: e.target.value })}
        />
        <input
          className="idea-input pbx-name-input"
          placeholder="Name, e.g. Reception"
          maxLength={40}
          value={draft.name}
          onChange={(e) => setDraft({ ...draft, name: e.target.value })}
        />
        {sites.length > 0 && (
          <select className="idea-input" value={draft.site_id} onChange={(e) => setDraft({ ...draft, site_id: e.target.value })}
            aria-label="Site">
            <option value="">No site</option>
            {sites.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
        )}
        <button className="ticket-action-btn ticket-action-btn-primary" disabled={busy || !draft.name.trim()}>
          Add extension
        </button>
        <span className="pbx-hint">Leave the number blank to use the next free one.</span>
      </form>

      <table className="users-table">
        <thead>
          <tr><th>Ext</th><th>Name</th><th>Phone</th><th>Enabled</th><th>Actions</th></tr>
        </thead>
        <tbody>
          {config.extensions.flatMap((e) => {
            const s = status?.extensions?.[e.ext];
            const rows = [
              <tr key={e.ext} className={e.enabled ? "" : "pbx-row-disabled"}>
                <td>{e.ext}</td>
                <td>
                  {editing?.ext === e.ext ? (
                    <span className="pbx-inline-edit">
                      <input
                        className="idea-input"
                        maxLength={40}
                        value={editing.name}
                        autoFocus
                        onChange={(ev) => setEditing({ ...editing, name: ev.target.value })}
                      />
                      <button
                        className="ticket-action-btn ticket-action-btn-primary"
                        disabled={busy || !editing.name.trim()}
                        onClick={async () => {
                          if (await send("PUT", `/extensions/${e.ext}`, { name: editing.name, enabled: e.enabled }, "Name updated.")) setEditing(null);
                        }}
                      >Save</button>
                      <button className="ticket-action-btn" onClick={() => setEditing(null)}>Cancel</button>
                    </span>
                  ) : <>{e.name}{e.site_id && siteName(e.site_id) ? <span className="pbx-hint"> · {siteName(e.site_id)}</span> : null}</>}
                  {e.outbound_cid && <div className="pbx-hint">Shows {e.outbound_cid}</div>}
                  {forwardingBadge(forwarding.extensions[e.ext]) && (
                    <div className="pbx-hint">{forwardingBadge(forwarding.extensions[e.ext])}</div>
                  )}
                </td>
                <td>
                  {!e.enabled ? "—" : (
                    <><StatusDot status={s?.status || "Unavail"} /> {s?.status === "Avail" ? "Registered" : "Offline"}</>
                  )}
                </td>
                <td>
                  <label className="pbx-toggle">
                    <input
                      type="checkbox"
                      checked={e.enabled}
                      disabled={busy}
                      onChange={() => send("PUT", `/extensions/${e.ext}`, { name: e.name, enabled: !e.enabled },
                        e.enabled ? `Extension ${e.ext} disabled. Its phone will be logged out.` : `Extension ${e.ext} enabled.`)}
                    />
                    {e.enabled ? "On" : "Off"}
                  </label>
                </td>
                <td className="pbx-actions">
                  <button className="ticket-action-btn" onClick={() => setEditing({ ext: e.ext, name: e.name })}>Rename</button>
                  <button className="ticket-action-btn" onClick={() => showCreds(e.ext)}>
                    {creds?.ext === e.ext ? "Hide setup" : "Phone setup"}
                  </button>
                  <button
                    className="ticket-action-btn"
                    disabled={busy}
                    onClick={async () => {
                      if (!window.confirm(`Give extension ${e.ext} a new password? The phone using it will stop working until you enter the new one.`)) return;
                      if (await send("POST", `/extensions/${e.ext}/reset-password`, null, "New password set.")) {
                        setCreds(null);
                        showCreds(e.ext);
                      }
                    }}
                  >New password</button>
                  <button
                    className="ticket-action-btn idea-delete-btn"
                    disabled={busy}
                    onClick={() => window.confirm(`Delete extension ${e.ext} (${e.name})? This can't be undone.`) &&
                      send("DELETE", `/extensions/${e.ext}`, null, `Extension ${e.ext} deleted.`)}
                  >Delete</button>
                </td>
              </tr>,
            ];
            if (creds?.ext === e.ext) {
              rows.push(
                <tr key={`${e.ext}-creds`}>
                  <td colSpan={5} className="ticket-action-panel">
                    <SetupQr key={e.ext} ext={e.ext} savedEmail={e.setup_email} apiBase={apiBase} reload={reload} />
                    <div className="ticket-action-label">Or enter these in the phone app for extension {e.ext}:</div>
                    <CopyField label="Server" value={creds.server} />
                    <CopyField label="Port" value={creds.port} />
                    <CopyField label="Transport" value={creds.transport} />
                    <CopyField label="Encryption" value={creds.media_encryption} />
                    <CopyField label="Username" value={creds.username} />
                    <CopyField label="Password" value={creds.password} />
                    <CopyField label="Voicemail" value={creds.voicemail_number} />
                    <CopyField label="Voicemail PIN" value={creds.voicemail_pin} />
                    <button
                      className="ticket-action-btn"
                      disabled={busy}
                      onClick={async () => {
                        if (await send("POST", `/extensions/${e.ext}/reset-voicemail-pin`, null, "New voicemail PIN set.")) {
                          setCreds(null);
                          showCreds(e.ext);
                        }
                      }}
                    >New voicemail PIN</button>
                    <VoicemailAccess ext={e.ext} nopin={e.vm_nopin} send={send} busy={busy}
                      onPin={() => { setCreds(null); showCreds(e.ext); }} />
                    <VoicemailEmail ext={e.ext} current={e.voicemail_email} send={send} busy={busy} />
                    <OutboundCid ext={e.ext} current={e.outbound_cid} fallback={config.settings.outbound_cid}
                      dids={config.inbound_routes.map((r) => r.did)} send={send} busy={busy} />
                    <RingMode ext={e.ext} current={e.ring_mode} send={send} busy={busy} />
                    {sites.length > 0 && (
                      <label className="idea-field pbx-gap">Site{" "}
                        <select className="idea-input" value={e.site_id || ""} disabled={busy}
                          onChange={(ev) => send("PUT", `/extensions/${e.ext}/site`, { site_id: ev.target.value ? Number(ev.target.value) : null },
                            `Extension ${e.ext}: ${ev.target.value ? siteName(Number(ev.target.value)) : "no site"}.`)}>
                          <option value="">No site</option>
                          {sites.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
                        </select>
                      </label>
                    )}
                    <label className="pbx-toggle pbx-gap">
                      <input type="checkbox" checked={e.record} disabled={busy}
                        onChange={(ev) => send("PUT", `/extensions/${e.ext}/recording`, { always: ev.target.checked },
                          ev.target.checked ? `Every call ${e.ext} answers or makes is recorded from now on.` : `${e.ext}'s calls are no longer recorded.`)} />
                      Record every call (see Recordings for the notice callers hear)
                    </label>
                    <Forwarding ext={e.ext} current={forwarding.extensions[e.ext]} available={forwarding.available}
                      send={send} busy={busy} reload={loadForwarding} />
                    {!creds.server && <p className="pbx-hint">Set PBX_PUBLIC_HOST in the dashboard's .env to show the server name here.</p>}
                  </td>
                </tr>
              );
            }
            return rows;
          })}
        </tbody>
      </table>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Desk phones (Yealink; registered in RPS automatically when it's set up)
// ---------------------------------------------------------------------------

function DeskPhonesSection({ config, send, busy, apiBase }) {
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState({ mac: "", ext: "", model: "" });
  const [open, setOpen] = useState(null); // mac whose RPS details are showing
  const [keysOpen, setKeysOpen] = useState(null); // mac whose keys are showing
  const extName = (n) => config.extensions.find((e) => e.ext === n)?.name || "?";

  const load = useCallback(async () => {
    const res = await fetch(`${apiBase}/api/pbx/desk-phones`);
    if (res.ok) setData(await res.json());
  }, [apiBase]);
  useEffect(() => { load(); }, [load, config]); // config reloads when the tenant changes

  const act = async (method, path, body, text) => {
    const result = await send(method, path, body, text);
    await load();
    return result;
  };

  const add = async (e) => {
    e.preventDefault();
    const mac = draft.mac.replace(/[\s:.-]/g, "").toLowerCase();
    if (await act("POST", "/desk-phones", { ...draft, ext: draft.ext || config.extensions[0]?.ext || "" },
      data.rps ? "Phone added (see its RPS status in the list)." : "Phone added. Set it up with the details below.")) {
      setDraft({ mac: "", ext: "", model: "" });
      setOpen(mac);
    }
  };

  if (!data) return <section className="panel"><p className="panel-empty">Loading…</p></section>;

  return (
    <section className="panel">
      <h2>Desk phones (Yealink)</h2>
      {!data.ready && (
        <p className="pbx-hint">Set PBX_DESKPHONE_BASE_URL (or PBX_PROVISION_BASE_URL) and PBX_PUBLIC_HOST in the dashboard's .env first.</p>
      )}
      <p className="pbx-hint">
        {data.rps ? "Add the phone here: it's registered in Yealink RPS by itself, so out of the box (or after a factory reset) it sets itself up. "
          : "Add the phone here, then set it up on its web page (Auto Provision) with the details shown for it, or add it in Yealink RPS (set PBX_RPS_ACCESS_KEY and PBX_RPS_ACCESS_SECRET to do that automatically). "}
        Older models (T41P, T46G) may not be served by RPS: set those up by hand. It then checks for changes every{" "}
        {data.repeat_minutes} minutes and whenever it restarts. Each desk phone needs its own extension
        (an extension takes one device at a time). The first key is its own line; the others are
        blank until chosen (Keys, here, or by the person in the portal): each a busy lamp for one extension (lit while on a
        call, flashing while ringing: press to call, or to answer it while it rings). They're kept with the extension.
      </p>
      <form className="idea-form-row pbx-add-row" onSubmit={add}>
        <input
          className="idea-input"
          placeholder="MAC, e.g. 80:5E:C0:12:34:56"
          value={draft.mac}
          onChange={(e) => setDraft({ ...draft, mac: e.target.value })}
        />
        <select
          className="idea-select pbx-select"
          value={draft.ext || config.extensions[0]?.ext || ""}
          onChange={(e) => setDraft({ ...draft, ext: e.target.value })}
        >
          {config.extensions.map((e) => <option key={e.ext} value={e.ext}>{e.ext} {e.name}</option>)}
        </select>
        <input
          className="idea-input pbx-num-input"
          placeholder="Model"
          list="pbx-yealink-models"
          value={draft.model}
          onChange={(e) => setDraft({ ...draft, model: e.target.value })}
        />
        <datalist id="pbx-yealink-models">
          {data.models.map((m) => <option key={m} value={m} />)}
        </datalist>
        <button className="ticket-action-btn ticket-action-btn-primary" disabled={busy || !draft.mac.trim()}>Add phone</button>
      </form>

      {data.phones.length === 0 ? (
        <p className="panel-empty">No desk phones yet.</p>
      ) : (
        <table className="users-table">
          <thead><tr><th>MAC</th><th>Model</th><th>Extension</th><th>Last check</th><th>Actions</th></tr></thead>
          <tbody>
            {data.phones.flatMap((p) => {
              const rows = [
                <tr key={p.mac}>
                  <td><code>{p.mac_pretty}</code>
                    {data.rps && p.make !== "cisco" && p.rps_status === "registered" && <div className="pbx-hint">In RPS</div>}
                    {data.rps && p.make !== "cisco" && p.rps_status && p.rps_status !== "registered" && (
                      <div className="pbx-warning" title={p.rps_detail}>Not in RPS: {p.rps_detail}</div>)}</td>
                  <td>{p.model || "—"}
                    {p.firmware && <div className="pbx-hint">{p.firmware}{p.upgrade_to ? ` → ${p.upgrade_to}` : ""}
                      {p.upgrade_stuck && " (stuck: left alone; check the file's version, then choose the target again)"}</div>}</td>
                  <td>
                    <select
                      className="idea-select pbx-select"
                      value={p.ext}
                      disabled={busy}
                      onChange={(e) => act("PUT", `/desk-phones/${p.mac}`, { ext: e.target.value, model: p.model },
                        `Phone ${p.mac_pretty} is now extension ${e.target.value}. It picks this up within ${data.repeat_minutes} minutes.`)}
                    >
                      {config.extensions.map((e) => <option key={e.ext} value={e.ext}>{e.ext} {e.name}</option>)}
                      {!config.extensions.some((e) => e.ext === p.ext) && <option value={p.ext}>{p.ext} (deleted)</option>}
                    </select>
                    {config.extensions.some((e) => e.ext === p.ext) || <div className="pbx-hint">Logged out: extension gone</div>}
                  </td>
                  <td>
                    {p.last_fetch_at ? (
                      <span title={p.last_fetch_agent || ""}>{new Date(p.last_fetch_at).toLocaleString()}<br />
                        <span className="pbx-hint">from {p.last_fetch_ip}</span></span>
                    ) : <span className="pbx-hint">Never</span>}
                  </td>
                  <td className="pbx-actions">
                    <button className="ticket-action-btn" onClick={() => setKeysOpen(keysOpen === p.mac ? null : p.mac)}>
                      {keysOpen === p.mac ? "Hide keys" : "Keys"}
                    </button>
                    <button className="ticket-action-btn" onClick={() => setOpen(open === p.mac ? null : p.mac)}>
                      {open === p.mac ? "Hide details" : "Setup details"}
                    </button>
                    <a className="ticket-action-btn" href={`${apiBase}/api/pbx/desk-phones/${p.mac}/config.cfg`}
                      target="_blank" rel="noreferrer">View config</a>
                    <button
                      className="ticket-action-btn"
                      disabled={busy}
                      onClick={() => window.confirm(`Make a new provisioning password for ${p.mac_pretty}? The phone can't fetch changes until it has the new one${data.rps ? " (RPS is updated: factory-reset the phone)" : " (enter it on the phone)"}.`) &&
                        act("POST", `/desk-phones/${p.mac}/new-password`, null, p.make === "cisco" ? "New password made: put the new Profile Rule on the phone." : data.rps ? "New password made and sent to RPS: factory-reset the phone." : "New password made: enter it on the phone.")}
                    >New password</button>
                    {data.rps && p.make !== "cisco" && p.rps_status !== "registered" && (
                      <button className="ticket-action-btn" disabled={busy}
                        onClick={() => act("POST", `/desk-phones/${p.mac}/rps`, null, "Synced with RPS (see its status in the list).")}>Sync with RPS</button>
                    )}
                    <button
                      className="ticket-action-btn idea-delete-btn"
                      disabled={busy}
                      onClick={() => window.confirm(`Remove phone ${p.mac_pretty} (extension ${p.ext} ${extName(p.ext)})? It keeps its last settings until it's reset.`) &&
                        act("DELETE", `/desk-phones/${p.mac}`, null, `Phone ${p.mac_pretty} removed${data.rps ? " (and from RPS)" : ""}. Give extension ${p.ext} a new password if the phone has left your hands.`)}
                    >Remove</button>
                  </td>
                </tr>,
              ];
              if (keysOpen === p.mac) {
                rows.push(
                  <tr key={`${p.mac}-keys`}>
                    <td colSpan={5} className="ticket-action-panel">
                      <ConsoleDeskKeys ext={p.ext} apiBase={apiBase} send={send} busy={busy} />
                    </td>
                  </tr>
                );
              }
              if (open === p.mac) {
                rows.push(
                  <tr key={`${p.mac}-rps`}>
                    <td colSpan={5} className="ticket-action-panel">
                      {p.make === "cisco" ? <>
                      <div className="ticket-action-label">On the Cisco's web page (sign in as admin → advanced → Voice → Provisioning → Configuration Profile):</div>
                      <CopyField label="Profile Rule" value={p.profile_rule} />
                      <p className="pbx-hint">Paste it into Profile Rule and press Submit All Changes: the phone fetches its settings within a minute
                        (or restart the phone). A factory reset clears it, so paste it again after one. Not for Cisco yet: firmware upgrades.</p>
                      <div className="ticket-action-label">Its web page's login once it has fetched its settings (this replaces the admin password chosen on the phone; a factory reset brings back the first-start prompt):</div>
                      <CopyField label="User" value="admin" />
                      <CopyField label="Password" value={p.admin_password} />
                      </> : <>
                      <div className="ticket-action-label">On the phone's web page (Settings → Auto Provision){data.rps ? "" : ", or in Yealink RPS for MAC " + p.mac_pretty}:</div>
                      <CopyField label="Server URL" value={data.server_url} />
                      <CopyField label="Username" value={p.username} />
                      <CopyField label="Password" value={p.password} />
                      <div className="ticket-action-label">The phone's web page (Status/Settings) login once it has fetched its config (admin/admin before, and again after a factory reset):</div>
                      <CopyField label="User" value="admin" />
                      <CopyField label="Password" value={p.admin_password} />
                      <p className="pbx-hint">On the phone: enter the URL, username and password, Confirm, then Autoprovision Now. A factory reset clears them, so enter them again
                        after one.</p>
                      </>}
                    </td>
                  </tr>
                );
              }
              return rows;
            })}
          </tbody>
        </table>
      )}
      {data.rps && <RpsCheck apiBase={apiBase} phones={data.phones} />}
      <FirmwareSection apiBase={apiBase} />
    </section>
  );
}

// The keys chosen for an extension's desk phone (as staff and admins choose them in the portal): key 1 its
// own line, each other one a busy lamp for one extension, or nothing.
function ConsoleDeskKeys({ ext, apiBase, send, busy }) {
  const [view, setView] = useState(null);
  const [chosen, setChosen] = useState({}); // position -> "blf:<ext>" | "group:<number>" | "speed:"
  const [speed, setSpeed] = useState({}); // position -> { target, label }, for speed dials
  const SPEED = "speed:";
  const take = (v) => {
    setView(v);
    setChosen(Object.fromEntries(v.keys.map((k) => [k.position, k.kind === "speed" ? SPEED : `${k.kind}:${k.target}`])));
    setSpeed(Object.fromEntries(v.keys.filter((k) => k.kind === "speed").map((k) => [k.position, { target: k.target, label: k.name }])));
  };
  useEffect(() => {
    fetch(`${apiBase}/api/pbx/desk-keys/${ext}`, { headers: tenantHeaders() }).then((r) => (r.ok ? r.json() : null)).then((v) => v && take(v));
  }, [apiBase, ext]);
  if (!view) return <p className="pbx-hint">Loading…</p>;
  const parse = (v) => { const i = (v || "").indexOf(":"); return { kind: v.slice(0, i), target: v.slice(i + 1) }; };
  const byExt = Object.fromEntries(view.options.map((o) => [o.ext, o]));
  const groups = view.groups || [];
  const byGroup = Object.fromEntries(groups.map((g) => [g.number, g]));
  const name = (o) => `${o.ext} ${o.name}${o.site ? ` - ${o.site}` : ""}`;
  const describe = (v, pos) => { const { kind, target } = parse(v);
    if (kind === "speed") return `speed dial ${speed[pos]?.label || speed[pos]?.target || ""}`;
    return kind === "group" ? `ring group ${target}${byGroup[target] ? ` ${byGroup[target].name}` : ""}` : (byExt[target] ? name(byExt[target]) : target); };
  const known = (v) => { const { kind, target } = parse(v); return kind === "speed" || (kind === "group" ? byGroup[target] : byExt[target]); };
  const last = view.keys_available + 1;
  const extra = Object.entries(chosen).filter(([pos, v]) => Number(pos) > last && v);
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
    const r = await send("PUT", `/desk-keys/${ext}`, { keys }, "Keys saved: Send to phone now, or the phone picks them up at its next check.");
    if (r && r.keys) take(r);
  };
  return (
    <div>
      <div className="ticket-action-label">Keys on extension {ext}'s {view.model || "phone"} ({view.keys_available} besides its own line).
        A ring group key flashes while one of the group's calls rings: press to answer it, or to call the group. A speed dial calls any number.</div>
      {Array.from({ length: view.keys_available }, (_, i) => i + 2).map((pos) => {
        const v = chosen[pos] || "";
        return (
          <div key={pos} style={{ margin: "4px 0" }}>
            <span className="pbx-hint">Key {pos}</span>{" "}
            <select className="idea-select pbx-select" value={v} disabled={busy}
              onChange={(e) => setChosen({ ...chosen, [pos]: e.target.value })}>
              <option value="">Not used</option>
              {v && !known(v) && <option value={v}>{describe(v, pos)} (switched off or removed: blank for now)</option>}
              <option value={SPEED}>Speed dial…</option>
              <optgroup label="Extension">
                {view.options.map((o) => <option key={o.ext} value={`blf:${o.ext}`}>{name(o)}</option>)}
              </optgroup>
              {groups.length > 0 && (
                <optgroup label="Ring group">
                  {groups.map((g) => <option key={g.number} value={`group:${g.number}`}>Ring group {g.number} {g.name}</option>)}
                </optgroup>
              )}
            </select>
            {v === SPEED && (
              <>
                {" "}<input className="idea-input" placeholder="Number" maxLength={24} size={14} disabled={busy}
                  value={speed[pos]?.target || ""} onChange={(e) => setDial(pos, "target", e.target.value)} />
                {" "}<input className="idea-input" placeholder="Label" maxLength={20} size={16} disabled={busy}
                  value={speed[pos]?.label || ""} onChange={(e) => setDial(pos, "label", e.target.value)} />
              </>
            )}
          </div>
        );
      })}
      {extra.length > 0 && <p className="pbx-hint">Kept for a phone with more keys: {extra.map(([pos, v]) => `key ${pos} (${describe(v, pos)})`).join(", ")}.</p>}
      <button className="ticket-action-btn" disabled={busy} onClick={save}>Save keys</button>{" "}
      {unsaved && <p className="pbx-hint">Changes not saved yet: save them first, as the phone is only sent what's saved.</p>}
      <button className="ticket-action-btn" disabled={busy || unsaved} title={unsaved ? "Save your changes first" : undefined}
        onClick={() => send("POST", `/desk-keys/${ext}/send`, null, "Sent: the phone fetches its settings now (allow a minute; a Cisco may restart).")}>
        Send to phone now</button>
    </div>
  );
}

// Read-only calls to Yealink RPS: is the connection (keys, signing, host)
// right, and what does RPS know about a MAC.
function RpsCheck({ apiBase, phones }) {
  const [mac, setMac] = useState(phones[0]?.mac_pretty || "");
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const test = async () => {
    setBusy(true);
    const res = await fetch(`${apiBase}/api/pbx/rps/check?mac=${encodeURIComponent(mac)}`, { headers: tenantHeaders() });
    const data = await res.json().catch(() => ({}));
    setResult(res.ok ? data : { error: data.detail || `Error ${res.status}` });
    setBusy(false);
  };
  const line = (label, r) => r && (
    <li>{label}: {r.ok ? <code>{JSON.stringify(r.data)}</code> : <span className="pbx-warning">{r.message} ({r.error})</span>}</li>
  );
  return (
    <>
      <h3>Yealink RPS</h3>
      <div className="idea-form-row">
        <input className="idea-input" placeholder="MAC, e.g. 00:15:65:B0:41:47" value={mac} onChange={(e) => setMac(e.target.value)} />
        <button className="ticket-action-btn" disabled={busy || !mac.trim()} onClick={test}>{busy ? "Testing…" : "Test RPS connection"}</button>
        <span className="pbx-hint">Read-only: changes nothing in RPS.</span>
      </div>
      {result?.error && <p className="pbx-warning">{result.error}</p>}
      {result && !result.error && (
        <ul className="pbx-hint">
          {line(`Is ${result.mac} in RPS (existed, and ours)`, result.mac)}
          {line("Its registration", result.device)}
          {line("Our server entries (tests the signing of requests with a body)", result.servers)}
        </ul>
      )}
    </>
  );
}

// Uploads a file as the request body; onProgress(percent), then
// onProgress(null) once it's sent and the server is checking it.
function sendRaw(url, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    Object.entries(tenantHeaders()).forEach(([k, v]) => xhr.setRequestHeader(k, v));
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100)); };
    xhr.upload.onload = () => onProgress(null);
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else if (xhr.status === 413 && !data.detail) reject(new Error("Too big for the web server: raise client_max_body_size in the /phone-api/ location (see the README)."));
      else reject(new Error(data.detail || `Error ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("The upload failed. Check your connection and try again."));
    xhr.send(file);
  });
}

// The firmware library: server-wide, for every tenant's phones.
function FirmwareSection({ apiBase }) {
  const [fw, setFw] = useState(null);
  const [draft, setDraft] = useState({ model: "T46G", version: "" });
  const [file, setFile] = useState(null);
  const [progress, setProgress] = useState(undefined);
  const [note, setNote] = useState(null);
  const load = useCallback(async () => {
    const res = await fetch(`${apiBase}/api/pbx/desk-firmware`, { headers: tenantHeaders() });
    if (res.ok) setFw(await res.json());
  }, [apiBase]);
  useEffect(() => { load(); }, [load]);
  const call = async (method, path, body) => {
    setNote(null);
    const res = await fetch(`${apiBase}/api/pbx${path}`, {
      method, headers: { "Content-Type": "application/json", ...tenantHeaders() }, body: body ? JSON.stringify(body) : undefined });
    const data = await res.json().catch(() => ({}));
    setNote({ ok: res.ok, text: res.ok ? data.message : data.detail || "Something went wrong." });
    await load();
  };
  const upload = async (e) => {
    e.preventDefault();
    setNote(null);
    setProgress(0);
    try {
      const q = new URLSearchParams({ model: draft.model, version: draft.version.trim() });
      const r = await sendRaw(`${apiBase}/api/pbx/desk-firmware?${q}`, file, setProgress);
      setNote({ ok: true, text: r.message });
      setDraft({ ...draft, version: "" });
      setFile(null);
      e.target.reset();
    } catch (err) {
      setNote({ ok: false, text: err.message });
    }
    setProgress(undefined);
    await load();
  };
  if (!fw) return null;
  const models = [...new Set(fw.files.map((f) => f.model))];
  const mb = (n) => `${(n / 1024 / 1024).toFixed(1)} MB`;
  const running = (model) => Object.entries(fw.fleet[model] || {}).map(([v, n]) => `${n} on ${v}`).join(", ");
  return (
    <>
      <h3>Firmware</h3>
      <p className="pbx-hint">
        Server-wide, for every tenant's phones. Upload a model's .rom and choose it as that model's target: a phone of that
        model on any other version is told to install it at its next check (it restarts by itself), and a phone already on
        it is left alone. Older versions stay here, so you can go back, but never below what the phone needs to reach
        this server (a T46G below 28.83 can't connect: it would strand itself and need upgrading by hand). For the same
        reason a T46G's first upgrade to 28.83 is by hand. A phone still on another version after 3 tries is left alone
        and shown as stuck: usually the file isn't the version it was labelled.
      </p>
      {models.length > 0 && (
        <table className="users-table">
          <thead><tr><th>Model</th><th>Target</th><th>Phones</th></tr></thead>
          <tbody>
            {models.map((m) => (
              <tr key={m}>
                <td>{m}</td>
                <td>
                  <select className="idea-select pbx-select" value={fw.targets[m] || ""}
                    onChange={(e) => {
                      const id = e.target.value ? Number(e.target.value) : null;
                      const v = fw.files.find((f) => f.id === id)?.version;
                      if (window.confirm(id ? `Send ${m} ${v} to every ${m} phone on another version? Each restarts to install it.`
                        : `Leave ${m} phones on whatever they run?`)) call("PUT", `/desk-firmware/target/${m}`, { firmware_id: id });
                    }}>
                    <option value="">Leave as they are</option>
                    {fw.files.filter((f) => f.model === m).map((f) => <option key={f.id} value={f.id}>{f.version}</option>)}
                  </select>
                </td>
                <td>{running(m) || <span className="pbx-hint">None reporting yet</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {fw.files.length > 0 && (
        <table className="users-table">
          <thead><tr><th>File</th><th>Size</th><th>SHA-256</th><th>Added</th><th>Actions</th></tr></thead>
          <tbody>
            {fw.files.map((f) => (
              <tr key={f.id}>
                <td><code>{f.name}</code></td>
                <td>{mb(f.size)}</td>
                <td><code title={f.sha256}>{f.sha256.slice(0, 12)}…</code></td>
                <td>{new Date(f.uploaded_at).toLocaleString()}</td>
                <td className="pbx-actions">
                  <button className="ticket-action-btn idea-delete-btn" disabled={fw.targets[f.model] === f.id}
                    title={fw.targets[f.model] === f.id ? "It's the target: choose another first" : ""}
                    onClick={() => window.confirm(`Remove ${f.name} from the library?`) && call("DELETE", `/desk-firmware/${f.id}`)}>
                    Remove</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form className="idea-form-row pbx-add-row" onSubmit={upload}>
        <select className="idea-select pbx-select" value={draft.model} onChange={(e) => setDraft({ ...draft, model: e.target.value })}>
          {fw.models.map((m) => <option key={m} value={m}>{m}</option>)}
        </select>
        <input className="idea-input pbx-num-input" placeholder="Version, e.g. 28.83.0.120" value={draft.version}
          onChange={(e) => setDraft({ ...draft, version: e.target.value })} />
        <input type="file" accept=".rom" onChange={(e) => setFile(e.target.files[0] || null)} />
        <button className="ticket-action-btn ticket-action-btn-primary"
          disabled={progress !== undefined || !file || !draft.version.trim()}>Upload</button>
      </form>
      {progress !== undefined && (
        <div className="pbx-progress-wrap">
          <div className="pbx-progress-label">{progress === null ? "Checking the file…" : `Uploading ${progress}%`}</div>
          <div className="pbx-progress">
            <div className={`pbx-progress-bar ${progress === null ? "pbx-progress-busy" : ""}`}
              style={progress === null ? undefined : { width: `${progress}%` }} />
          </div>
        </div>
      )}
      {note && <p className={note.ok ? "pbx-hint" : "pbx-warning"}>{note.text}</p>}
      <p className="pbx-hint">Up to {fw.max_mb} MB. The version is what the phone's Status page shows for it.</p>
    </>
  );
}

// ---------------------------------------------------------------------------
// Click to call
// ---------------------------------------------------------------------------

const C2C_EXT_KEY = "pbx-click-to-call-ext";

// tel:+353-87-123-4567;ext=12 -> +353871234567 (parameters dropped)
export function numberFromTel(value) {
  let v = value || "";
  try { v = decodeURIComponent(v); } catch { /* use as is */ }
  v = v.replace(/^tel:/i, "").split(";")[0];
  return v.replace(/[^\d+*#]/g, "");
}

function ClickToCallSection({ config, send, busy, apiBase, initialNumber }) {
  const enabled = config.extensions.filter((e) => e.enabled);
  const [ext, setExt] = useState(() => {
    try { return localStorage.getItem(C2C_EXT_KEY) || ""; } catch { return ""; }
  });
  const [number, setNumber] = useState(initialNumber || "");
  const [route, setRoute] = useState(null);
  const [handler, setHandler] = useState("");
  useEffect(() => { if (initialNumber) setNumber(initialNumber); }, [initialNumber]);
  const from = enabled.some((e) => e.ext === ext) ? ext : enabled[0]?.ext || "";
  const isExt = /^(2\d\d|[2-8]\d{3})$/.test(number.trim());

  // What the call would do, before it's made: the route and price, or why
  // it would be refused. Numbers from tel: links come from any web page.
  useEffect(() => {
    const n = number.trim();
    if (!n || /^(2\d\d|[2-8]\d{3})$/.test(n)) { setRoute(null); return undefined; }
    const t = setTimeout(async () => {
      try {
        const res = await fetch(`${apiBase}/api/pbx/route-test?${new URLSearchParams({ number: n })}`);
        if (res.ok) setRoute(await res.json());
      } catch { setRoute(null); }
    }, 400);
    return () => clearTimeout(t);
  }, [number, apiBase]);

  const call = async (ev) => {
    ev.preventDefault();
    try { localStorage.setItem(C2C_EXT_KEY, from); } catch { /* not remembered */ }
    await send("POST", "/click-to-call", { ext: from, number },
      `Ringing extension ${from}. Answer it and the call to ${number.trim()} starts.`);
  };

  const registerTel = () => {
    try {
      navigator.registerProtocolHandler("tel", `${window.location.origin}${window.location.pathname}?call=%s`);
      setHandler("Asked the browser. Accept its prompt, then tel: links open here with the number filled in.");
    } catch (e) {
      setHandler(`This browser wouldn't do it: ${e.message}`);
    }
  };

  const r = route?.result;
  const blocked = !isExt && route && (!route.recognised || !!r?.refuse || !!r?.note);
  let preview = null;
  if (isExt) preview = <span>Extension {number.trim()}</span>;
  else if (route && !route.recognised) preview = <span className="pbx-warning">Not a number the phones can call.</span>;
  else if (r?.note) preview = <span className="pbx-warning">Dial emergency numbers from the phone itself.</span>;
  else if (r?.refuse) preview = <span className="pbx-warning">Would be refused: {r.refuse}</span>;
  else if (r?.routes?.length) {
    const first = r.candidates.find((c) => !c.dropped);
    preview = <span>{r.kind}, via {r.routes[0].label}{first?.per_min ? `, €${first.per_min}/min` : ""}</span>;
  }

  return (
    <section className="panel">
      <h2>Click to call</h2>
      <p className="pbx-hint">
        Your extension rings first, showing the number. Answer it and the call goes out as if you&rsquo;d dialled it:
        your caller ID, the price cap, billed to your extension. It rings even on do not disturb.
      </p>
      <form className="idea-form-row pbx-add-row" onSubmit={call}>
        <select className="idea-select pbx-select" value={from} onChange={(e) => setExt(e.target.value)}>
          {enabled.map((e) => <option key={e.ext} value={e.ext}>{e.ext} {e.name}</option>)}
        </select>
        <input
          className="idea-input"
          placeholder="Number, e.g. 087 123 4567, +44 20 8759 9036 or 202"
          value={number}
          onChange={(e) => setNumber(e.target.value)}
        />
        <button className="ticket-action-btn ticket-action-btn-primary"
          disabled={busy || !from || !number.trim() || blocked}>Call</button>
      </form>
      {preview && <div className="pbx-hint">{preview}</div>}
      {initialNumber && <p className="pbx-hint">Filled in from a tel: link. Check the number before you call.</p>}

      <div className="ticket-action-label pbx-gap">Call from links on other web pages</div>
      <p className="pbx-hint">
        Make this dashboard the browser&rsquo;s handler for phone number (tel:) links, e.g. in a CRM. Clicking one opens
        this page with the number filled in; it never calls until you press Call. Chrome, Edge and Firefox; not Safari.
      </p>
      {typeof navigator.registerProtocolHandler === "function" ? (
        <button className="ticket-action-btn" onClick={registerTel}>Open tel: links here</button>
      ) : <p className="pbx-hint">This browser can&rsquo;t do this.</p>}
      {handler && <p className="pbx-hint">{handler}</p>}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Call links: a URL anyone can open to call from their browser
// ---------------------------------------------------------------------------

const EMPTY_LINK = { label: "", target: "", video: false, max_minutes: 30, enabled: true };

function linkSnippets(link) {
  const esc = (v) => v.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
  return {
    signature: `<a href="${esc(link.url)}">Call me from your browser</a>`,
    button: `<a href="${esc(link.url)}" target="_blank" rel="noopener" style="display:inline-block;padding:12px 20px;border-radius:8px;background:#1f8a4c;color:#fff;text-decoration:none;font:600 16px sans-serif">Call us</a>`,
    iframe: `<iframe src="${esc(link.url)}" allow="microphone; camera" width="420" height="520" style="border:0"></iframe>`,
  };
}

function CallLinksSection({ config, send, busy, apiBase }) {
  const [data, setData] = useState(null);
  const [form, setForm] = useState(null); // null | { ...fields, id? }
  const [open, setOpen] = useState(null); // id whose snippets are showing

  const load = useCallback(async () => {
    const res = await fetch(`${apiBase}/api/pbx/call-links`);
    if (res.ok) setData(await res.json());
  }, [apiBase]);
  useEffect(() => { load(); }, [load, config]);

  const targets = [
    ...config.extensions.filter((e) => e.enabled).map((e) => ({ value: e.ext, label: `Extension ${e.ext} ${e.name}` })),
    ...config.ring_groups.map((g) => ({ value: g.number, label: `Ring group ${g.number} ${g.name}` })),
    ...config.ivr_menus.map((m) => ({ value: m.number, label: `IVR menu ${m.number} ${m.name}` })),
    ...config.business_hours.map((h) => ({ value: h.number, label: `Business hours ${h.number} ${h.name}` })),
  ];
  const targetName = (t) => targets.find((x) => x.value === t)?.label || `${t} (switched off or gone)`;

  const save = async (ev) => {
    ev.preventDefault();
    const body = { ...form, target: form.target || targets[0]?.value || "", max_minutes: Number(form.max_minutes) };
    const ok = form.id
      ? await send("PUT", `/call-links/${form.id}`, body, "Call link saved.")
      : await send("POST", "/call-links", body, "Call link created. Copy its URL or a snippet below.");
    if (ok) { setForm(null); load(); }
  };

  if (!data) return <section className="panel"><p className="panel-empty">Loading…</p></section>;

  return (
    <section className="panel">
      <h2>Call links</h2>
      <p className="pbx-hint">
        A link anyone can open to call an extension, ring group or IVR menu (with a keypad) from their browser, with no app or account: for an
        email signature, a website or a QR code. Browsers can only reach the targets of links that are switched on,
        never an outside line. At most 2 calls at once per link and 5 in all.
      </p>
      {!data.ready && (
        <div className="pbx-warning">Set PBX_PROVISION_BASE_URL and PBX_PUBLIC_HOST in the dashboard&rsquo;s .env, and set up
          /call/ and /pbx-ws in nginx (see the README), before links can work.</div>
      )}
      {!form && <button className="ticket-action-btn ticket-action-btn-primary pbx-gap" onClick={() => setForm({ ...EMPTY_LINK })}>New call link</button>}

      {form && (
        <form className="pbx-forwarding" onSubmit={save}>
          <label className="pbx-field"><span>Name (shown on the page and on the phone)</span>
            <input className="idea-input" maxLength={40} placeholder="e.g. Sales website" value={form.label}
              onChange={(e) => setForm({ ...form, label: e.target.value })} />
          </label>
          <label className="pbx-field"><span>Rings</span>
            <select className="idea-select pbx-select" value={form.target || targets[0]?.value || ""}
              onChange={(e) => setForm({ ...form, target: e.target.value })}>
              {targets.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
            </select>
          </label>
          <label className="pbx-field"><span>Longest call (minutes)</span>
            <input className="idea-input pbx-num-input" type="number" min={1} max={data.max_minutes} value={form.max_minutes}
              onChange={(e) => setForm({ ...form, max_minutes: e.target.value })} />
          </label>
          <label className="pbx-toggle">
            <input type="checkbox" checked={form.video} onChange={(e) => setForm({ ...form, video: e.target.checked })} />
            Allow video{!data.video_on && " (also turn on video calls under Extensions)"}
          </label>
          <label className="pbx-toggle">
            <input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
            Switched on
          </label>
          <div className="pbx-actions">
            <button className="ticket-action-btn ticket-action-btn-primary" disabled={busy || !form.label.trim()}>
              {form.id ? "Save" : "Create link"}</button>
            <button type="button" className="ticket-action-btn" onClick={() => setForm(null)}>Cancel</button>
          </div>
        </form>
      )}

      {data.links.length === 0 ? <p className="panel-empty">No call links yet.</p> : (
        <table className="users-table pbx-gap">
          <thead><tr><th>Name</th><th>Rings</th><th>Options</th><th>Last opened</th><th>Actions</th></tr></thead>
          <tbody>
            {data.links.flatMap((l) => {
              const rows = [
                <tr key={l.id} className={l.live ? "" : "pbx-row-disabled"}>
                  <td>{l.label}{!l.live && <div className="pbx-hint">{l.enabled ? "Not working: its target is off or gone" : "Switched off"}</div>}</td>
                  <td>{targetName(l.target)}</td>
                  <td>{l.video ? "Video, " : ""}{l.max_minutes} min</td>
                  <td>{l.last_opened_at ? new Date(l.last_opened_at).toLocaleString() : <span className="pbx-hint">Never</span>}</td>
                  <td className="pbx-actions">
                    <button className="ticket-action-btn" onClick={() => setOpen(open === l.id ? null : l.id)}>
                      {open === l.id ? "Hide" : "Link & snippets"}</button>
                    <button className="ticket-action-btn" onClick={() => setForm({ ...l })}>Edit</button>
                    <button className="ticket-action-btn" disabled={busy}
                      onClick={async () => window.confirm(`Give "${l.label}" a new URL? The current one stops working straight away, wherever it's been shared.`) &&
                        (await send("POST", `/call-links/${l.id}/new-url`, null, "New URL made. Update it wherever the link is shared.")) && load()}
                    >New URL</button>
                    <button className="ticket-action-btn idea-delete-btn" disabled={busy}
                      onClick={async () => window.confirm(`Delete "${l.label}"? The link stops working wherever it's been shared.`) &&
                        (await send("DELETE", `/call-links/${l.id}`, null, "Call link deleted.")) && load()}
                    >Delete</button>
                  </td>
                </tr>,
              ];
              if (open === l.id) {
                const sn = linkSnippets(l);
                rows.push(
                  <tr key={`${l.id}-snippets`}>
                    <td colSpan={5} className="ticket-action-panel">
                      <CopyField label="Link" value={l.url} />
                      {l.qr && <img className="pbx-qr-img" src={l.qr} alt={`QR code for ${l.label}`} />}
                      <div className="ticket-action-label">Email signature</div>
                      <CopyField label="HTML" value={sn.signature} />
                      <div className="ticket-action-label">Website button (opens the call in a new tab)</div>
                      <CopyField label="HTML" value={sn.button} />
                      <div className="ticket-action-label">Website, built into the page</div>
                      <CopyField label="HTML" value={sn.iframe} />
                      <p className="pbx-hint">Built in only works if the website allows it; the button always works.</p>
                    </td>
                  </tr>
                );
              }
              return rows;
            })}
          </tbody>
        </table>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Trunks & outbound
// ---------------------------------------------------------------------------

function TrunksSection({ config, status, send, busy, apiBase }) {
  const [form, setForm] = useState(config.settings);
  useEffect(() => setForm(config.settings), [config.settings]);
  const { trunks } = config;

  const move = (i, dir) => {
    const order = [...form.trunk_order];
    [order[i], order[i + dir]] = [order[i + dir], order[i]];
    setForm({ ...form, trunk_order: order });
  };
  const dirty = JSON.stringify(form) !== JSON.stringify(config.settings);
  const noneEnabled = !form.trunk_order.some((t) => form.trunks_enabled[t]);

  return (
    <>
    <section className="panel">
      <h2>Outbound trunks</h2>
      <p className="pbx-hint pbx-intro">
        Calls go out through the first enabled trunk, unless the table below sends that kind of number elsewhere.
        The next one is only tried if that trunk can't take the call (down, refused or congested), or it&rsquo;s at
        its most calls at once: set that to match what the carrier allows, counting calls in and out. When every
        trunk is full or down the caller hears the engaged tone. 112/999 always go via Irish VoIP, whatever is set
        here, and are never refused for being over the most calls.
      </p>
      <ol className="pbx-trunk-order">
        {form.trunk_order.map((key, i) => {
          const s = status?.trunks?.[key];
          return (
            <li key={key} className="idea-item pbx-trunk-row">
              <span className="pbx-order-num">{i + 1}</span>
              <StatusDot status={s?.status} />
              <span className="idea-title">{trunks[key].label}</span>
              <span className="pbx-hint">{trunks[key].host}{s?.rtt_ms != null && ` · ${s.rtt_ms} ms`}</span>
              <label className="pbx-toggle pbx-push">
                <input
                  type="checkbox"
                  checked={!!form.trunks_enabled[key]}
                  onChange={(e) => setForm({ ...form, trunks_enabled: { ...form.trunks_enabled, [key]: e.target.checked } })}
                />
                Use for outbound
              </label>
              <label className="idea-field" title="The most calls at once this carrier allows (its channels, in and out together), as set with the carrier. Empty: no ceiling here.">
                Most calls
                <input
                  className="idea-input pbx-num-input"
                  type="number"
                  min={1}
                  max={200}
                  placeholder="No limit"
                  value={form.trunk_max?.[key] ?? ""}
                  onChange={(e) => setForm({ ...form, trunk_max: { ...form.trunk_max, [key]: e.target.value } })}
                />
              </label>
              <button type="button" className="ticket-action-btn" disabled={i === 0} onClick={() => move(i, -1)} aria-label="Move up">↑</button>
              <button type="button" className="ticket-action-btn" disabled={i === form.trunk_order.length - 1} onClick={() => move(i, 1)} aria-label="Move down">↓</button>
            </li>
          );
        })}
      </ol>
      {noneEnabled && <div className="ticket-action-result ticket-action-result-error">With no trunk enabled, only extension-to-extension and emergency calls will work.</div>}

      <h3 className="pbx-subhead">Which trunk each kind of number uses</h3>
      <table className="users-table pbx-routes">
        <tbody>
          {Object.entries(config.number_types).map(([kind, label]) => (
            <tr key={kind}>
              <td>{label}</td>
              <td>
                <select
                  className="idea-select pbx-select"
                  value={form.routes[kind]}
                  onChange={(e) => setForm({ ...form, routes: { ...form.routes, [kind]: e.target.value } })}
                >
                  <option value="default">Trunk order above</option>
                  {form.trunk_order.map((t) => <option key={t} value={t}>{trunks[t].label} only</option>)}
                  <option value="cheapest">Cheapest route</option>
                  <option value="off">Blocked</option>
                </select>
                {trunks[form.routes[kind]] && !form.trunks_enabled[form.routes[kind]] && (
                  <small className="pbx-hint"> {trunks[form.routes[kind]].label} is off above, so these calls will fail.</small>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="pbx-hint">
        &ldquo;Only&rdquo; means no fallback: if that trunk can&rsquo;t take the call, it fails. &ldquo;Cheapest
        route&rdquo; tries the routes ticked below, cheapest first. Numbers that fit none of these (premium 15xx, short
        codes) are always refused.
      </p>

      <h3 className="pbx-subhead">Price cap and cheapest route</h3>
      <p className="pbx-hint pbx-intro">
        Before every outbound call (except 112/999) the dashboard drops any route whose rate sheet has no price for
        the number, or whose price is over the cap, in € per minute ex VAT. If none is left, the call is refused. If
        the dashboard doesn&rsquo;t answer (restarting or down), Irish numbers go out on the trunk order unchecked and
        international calls are refused, so keep a high safety cap on Voxbeam&rsquo;s portal too.
      </p>
      <div className="pbx-mapping">
        {[["default", "Default cap, € per minute *"], ...Object.keys(config.number_types).map((k) => [k, `${config.number_types[k].split(" (")[0]} cap`])].map(([k, label]) => (
          <label key={k} className="pbx-field">
            <span>{label}</span>
            <input className="idea-input" placeholder={k === "default" ? "0.05" : `default (${form.caps.default || "—"})`}
              value={form.caps[k]} onChange={(e) => setForm({ ...form, caps: { ...form.caps, [k]: e.target.value } })} />
          </label>
        ))}
      </div>
      <div className="ticket-action-label">Routes &ldquo;Cheapest route&rdquo; may use</div>
      <div className="pbx-member-grid">
        {config.all_routes.map((r) => (
          <label key={r.key} className="pbx-toggle">
            <input type="checkbox" checked={!!form.lcr_allow[r.key]}
              onChange={(e) => setForm({ ...form, lcr_allow: { ...form.lcr_allow, [r.key]: e.target.checked } })} />
            {r.label}
          </label>
        ))}
      </div>
      <label className="pbx-field">
        <span>Browser calls at once, all tenants</span>
        <input className="idea-input pbx-num-input" type="number" min={1} max={200} value={form.web_max_total ?? 30}
          onChange={(e) => setForm({ ...form, web_max_total: Number(e.target.value) })} />
        <small className="pbx-hint">Calls through call links, every tenant together: what this server can carry (each
          tenant has its own limit too, in Tenants, and each link 2). Browser calls don&rsquo;t use a carrier, so they
          don&rsquo;t count in tenants&rsquo; calls at once.</small>
      </label>
      <div className="ticket-action-label">Caller IDs each route can show</div>
      <p className="pbx-hint">
        Carriers block calls showing their own country&rsquo;s numbers that arrive from abroad, so a caller ID has to
        leave through a carrier in its own country. List the calling codes each route can show (e.g. 353 for Irish
        numbers, 61 for Australian, or 353,61). A call then only goes out on routes that can show its caller ID; if
        none can, the tenant&rsquo;s main number is shown instead, and if not even that, the call is refused.
        <b> Empty means any caller ID</b>, as before: once you fill one in, fill in the routes that can&rsquo;t show
        everything too.
      </p>
      <div className="pbx-mapping">
        {config.all_routes.map((r) => (
          <label key={r.key} className="pbx-field">
            <span>{r.label}</span>
            <input className="idea-input" placeholder="any" value={form.cli_countries?.[r.key] ?? ""}
              onChange={(e) => setForm({ ...form, cli_countries: { ...form.cli_countries, [r.key]: e.target.value } })} />
          </label>
        ))}
      </div>

      <div className="pbx-fields">
        <label className="pbx-field">
          <span>Caller ID shown to people you call</span>
          <input
            className="idea-input"
            placeholder="+35312345678"
            value={form.outbound_cid}
            onChange={(e) => setForm({ ...form, outbound_cid: e.target.value })}
          />
          <small className="pbx-hint">Shown on outbound calls from extensions without their own, on emergency calls, and when no route can show an extension&rsquo;s own (see Caller IDs each route can show). An extension can have its own under Phone setup. A number outside Ireland in full (+61…).</small>
        </label>
        <label className="pbx-field">
          <span>Voxbeam route</span>
          <select
            className="idea-select pbx-select"
            value={form.voxbeam_prefix}
            onChange={(e) => setForm({ ...form, voxbeam_prefix: e.target.value })}
          >
            {Object.entries(config.voxbeam_routes).map(([prefix, label]) => (
              <option key={prefix} value={prefix}>{label} ({prefix})</option>
            ))}
          </select>
        </label>
        <label className="pbx-field">
          <span>Max simultaneous outbound calls</span>
          <input
            className="idea-input pbx-num-input"
            type="number"
            min={1}
            max={30}
            value={form.max_outbound}
            onChange={(e) => setForm({ ...form, max_outbound: Number(e.target.value) })}
          />
          <small className="pbx-hint">
            {config.tenant.main ? "A brake on toll fraud: extra calls get a busy tone."
              : "Calls in and out together. Extra calls out get a busy tone; extra calls in go to the main mailbox."}
          </small>
        </label>
        {!config.tenant.main && (
          <label className="pbx-field">
            <span>Main mailbox</span>
            <select className="idea-select pbx-select" value={form.main_mailbox}
              onChange={(e) => setForm({ ...form, main_mailbox: e.target.value })}>
              <option value="">The lowest extension</option>
              {config.extensions.map((e) => <option key={e.ext} value={e.ext}>{e.ext} · {e.name}</option>)}
            </select>
            <small className="pbx-hint">Takes incoming calls over the limit.</small>
          </label>
        )}
      </div>
      {!config.tenant.main && (
        <p className="pbx-hint">
          Caller ID, calls at once, the main mailbox and price caps are {config.tenant.name}&rsquo;s own. Trunks, their
          order and the routes for each kind of number are the server&rsquo;s: changing them here changes them for every
          tenant.
        </p>
      )}

      <div className="ticket-action-buttons">
        <button className="ticket-action-btn" disabled={!dirty || busy} onClick={() => setForm(config.settings)}>Undo changes</button>
        <button
          className="ticket-action-btn ticket-action-btn-primary"
          disabled={!dirty || busy}
          onClick={() => send("PUT", "/settings", form, "Trunk settings saved and applied.")}
        >Save</button>
      </div>
    </section>
    <RouteTest apiBase={apiBase} />
    <Coverage apiBase={apiBase} numberTypes={config.number_types} />
    </>
  );
}

// Try a number against the saved routing, and see the recent real checks.
function RouteTest({ apiBase }) {
  const [number, setNumber] = useState("");
  const [cli, setCli] = useState("");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  const run = async (e) => {
    e?.preventDefault();
    setError("");
    const res = await fetch(`${apiBase}/api/pbx/route-test?${new URLSearchParams({ number: number || "0", cli })}`);
    const d = await res.json().catch(() => ({}));
    if (res.ok) setData(d); else setError(d.detail || `Error ${res.status}`);
  };
  useEffect(() => { run(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const r = data?.result;
  const stale = data && data.last_outbound_call && data.last_outbound_call > data.started_at &&
    (!data.last_check || data.last_check < data.last_outbound_call);
  return (
    <section className="panel pbx-gap">
      <h2>Test a number</h2>
      <form className="idea-form-row" onSubmit={run}>
        <input className="idea-input" placeholder="e.g. +44 20 8759 9036 or 087 123 4567" value={number}
          onChange={(e) => setNumber(e.target.value)} />
        <input className="idea-input" placeholder="Showing caller ID (blank: the main number)" value={cli}
          onChange={(e) => setCli(e.target.value)} />
        <button className="ticket-action-btn ticket-action-btn-primary" disabled={!number.trim()}>Check</button>
        <span className="pbx-hint">Uses the saved settings: save changes above first.</span>
      </form>
      {error && <div className="ticket-action-result ticket-action-result-error">{error}</div>}
      {data && number && !data.recognised && <p className="pbx-hint">That number would be refused: it isn&rsquo;t a number type the phones can call.</p>}
      {r && r.note && <p>{r.note}</p>}
      {r && !r.note && (
        <>
          <p>
            <b>{r.refuse ? `Refused: ${r.refuse}` : `Tries ${r.routes.map((x) => x.label).join(", then ")}`}</b>
            {r.cli_note && <><br /><span className="pbx-tenant-flag">{r.cli_note}</span></>}
            <span className="pbx-hint"> · {r.kind}, {r.mode === "cheapest" ? "cheapest route" : r.mode === "default" ? "trunk order" : r.mode}, cap €{r.cap}/min</span>
          </p>
          <table className="users-table">
            <thead><tr><th>Route</th><th>Destination</th><th>€/min</th><th>2-min call €</th><th>Increments</th><th></th></tr></thead>
            <tbody>
              {r.candidates.map((c) => (
                <tr key={c.label} className={c.dropped ? "pbx-row-disabled" : ""}>
                  <td>{c.label}</td>
                  <td>{c.destination ? `${c.prefix} ${c.destination}` : "—"}</td>
                  <td>{c.per_min ?? "—"}</td>
                  <td>{c.typical ?? "—"}</td>
                  <td>{c.increments || "—"}{c.conn_fee && Number(c.conn_fee) ? ` + ${c.conn_fee} ${c.currency}` : ""}</td>
                  <td>{c.dropped || (c.expired ? "rate sheet expired" : "")}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="pbx-hint">&ldquo;Cheapest&rdquo; orders by the 2-minute call, so increments and connection fees count. Prices are ex VAT, in euro at the latest ECB rate.</p>
        </>
      )}
      {data?.expired_sheets?.length > 0 && (
        <div className="ticket-action-result ticket-action-result-error">
          Rate sheet expired for {data.expired_sheets.map((x) => `${x.label} (${x.expired.slice(0, 10)})`).join(", ")}.
          Its latest prices are still used, so the price cap won&rsquo;t see any rise until you upload the newer sheet
          in Billing.
        </div>
      )}
      {stale && (
        <div className="ticket-action-result ticket-action-result-error">
          Outbound calls have gone out since the dashboard started without a route check. Check that Asterisk&rsquo;s
          dialplan was reloaded and func_curl is running.
        </div>
      )}
      <div className="ticket-action-label pbx-gap">
        Recent route checks {data?.last_check ? `(last ${new Date(data.last_check).toLocaleString()})` : "(none since the dashboard started)"}
      </div>
      {data?.recent?.length ? (
        <table className="users-table">
          <thead><tr><th>When</th><th>Type</th><th>Number</th><th>Answer</th><th>Took</th></tr></thead>
          <tbody>
            {data.recent.map((x, i) => (
              <tr key={i}><td>{new Date(x.at).toLocaleTimeString()}</td><td>{x.kind}</td><td>+{x.number}</td>
                <td>{x.reply.startsWith("OK:") ? x.routes.join(" → ") : x.reply.replace("REFUSE:", "Refused: ")}
                  {x.note && <div className="pbx-hint">{x.note}</div>}</td><td>{x.ms} ms</td></tr>
            ))}
          </tbody>
        </table>
      ) : <p className="pbx-hint">None yet.</p>}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Inbound routing & ring groups
// ---------------------------------------------------------------------------

function DestinationSelect({ config, value, onChange }) {
  return (
    <select className="idea-select pbx-select" value={value} onChange={(e) => onChange(e.target.value)}>
      <optgroup label="Ring groups">
        {config.ring_groups.map((g) => <option key={g.number} value={g.number}>{g.number} · {g.name}</option>)}
      </optgroup>
      <optgroup label="Extensions">
        {config.extensions.map((e) => (
          <option key={e.ext} value={e.ext}>{e.ext} · {e.name}{e.enabled ? "" : " (disabled)"}</option>
        ))}
      </optgroup>
      <optgroup label="IVR menus">
        {config.ivr_menus.map((m) => <option key={m.number} value={m.number}>{m.number} · {m.name}</option>)}
      </optgroup>
      <optgroup label="Business hours">
        {config.business_hours.map((h) => <option key={h.number} value={h.number}>{h.number} · {h.name}</option>)}
      </optgroup>
    </select>
  );
}

const EMPTY_GROUP = { number: "", name: "", strategy: "ringall", ring_time: 25, members: [], overflow: "",
  queue_order: "ringall", max_wait: 300, wrapup: 5, max_callers: 0, announce: true, signed_in: [] };
const GROUP_HOW = { ringall: "Ring all", hunt: "Hunt", queue: "Queue" };

function InboundSection({ config, send, busy }) {
  const [route, setRoute] = useState({ did: "", label: "", target: config.settings.inbound_default });
  const [group, setGroup] = useState(null); // null | { ...fields, isNew }
  const nameOf = (n) =>
    config.ring_groups.find((g) => g.number === n)?.name || config.extensions.find((e) => e.ext === n)?.name ||
    config.ivr_menus.find((m) => m.number === n)?.name || config.business_hours.find((h) => h.number === n)?.name || "?";
  const extName = (n) => config.extensions.find((e) => e.ext === n);

  const saveGroup = async () => {
    const body = { name: group.name, strategy: group.strategy, ring_time: Number(group.ring_time), members: group.members,
      overflow: group.overflow || "", queue_order: group.queue_order, max_wait: Number(group.max_wait),
      wrapup: Number(group.wrapup), max_callers: Number(group.max_callers), announce: group.announce };
    const ok = group.isNew
      ? await send("POST", "/ringgroups", { ...body, number: group.number.trim() || null }, "Ring group created.")
      : await send("PUT", `/ringgroups/${group.number}`, body, "Ring group saved.");
    if (ok) setGroup(null);
  };

  return (
    <>
      <section className="panel">
        <h2>Inbound calls</h2>
        <div className="idea-form-row pbx-add-row">
          <span className="pbx-field-inline">All other incoming calls ring</span>
          <DestinationSelect
            config={config}
            value={config.settings.inbound_default}
            onChange={(v) => send("PUT", "/settings", { ...config.settings, inbound_default: v }, "Default destination updated.")}
          />
        </div>

        <table className="users-table">
          <thead><tr><th>Number called</th><th>Label</th><th>Rings</th><th></th></tr></thead>
          <tbody>
            {config.inbound_routes.length === 0 && (
              <tr><td colSpan={4} className="panel-empty">No number-specific routes. Every call goes to the default above.</td></tr>
            )}
            {config.inbound_routes.map((r) => (
              <tr key={r.did}>
                <td>+{r.did}</td>
                <td>{r.label || "—"}</td>
                <td>{r.target} · {nameOf(r.target)}</td>
                <td className="pbx-actions">
                  <button
                    className="ticket-action-btn idea-delete-btn"
                    disabled={busy}
                    onClick={() => send("DELETE", `/inbound/${r.did}`, null, "Route removed.")}
                  >Remove</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        <form
          className="idea-form-row pbx-add-row pbx-gap"
          onSubmit={async (e) => {
            e.preventDefault();
            if (await send("POST", "/inbound", route, "Route saved.")) setRoute({ ...route, did: "", label: "" });
          }}
        >
          <input className="idea-input" placeholder="Your number, e.g. 01 234 5678" value={route.did}
            onChange={(e) => setRoute({ ...route, did: e.target.value })} />
          <input className="idea-input pbx-name-input" placeholder="Label (optional)" maxLength={40} value={route.label}
            onChange={(e) => setRoute({ ...route, label: e.target.value })} />
          <DestinationSelect config={config} value={route.target} onChange={(v) => setRoute({ ...route, target: v })} />
          <button className="ticket-action-btn ticket-action-btn-primary" disabled={busy || !route.did.trim()}>Add route</button>
        </form>
      </section>

      <section className="panel pbx-gap">
        <h2>Ring groups</h2>
        <p className="pbx-hint pbx-intro">
          Ring all rings every member at once. Hunt rings them one after another, for the ring time each. Queue holds
          callers in line, with music and their place, for the members signed in and free (staff sign in and out
          on the portal or with *45 / *45 + the group's number; click a member here). Phones can also dial a
          group's number directly. Queues need the one-time queues.conf include (README).
        </p>

        {config.ring_groups.length === 0 && !group && <p className="panel-empty">No ring groups yet.</p>}
        <ul className="idea-list">
          {config.ring_groups.map((g) => (
            <li key={g.number} className="idea-item">
              <div className="idea-item-head">
                <span className="idea-priority idea-priority-medium">{g.number}</span>
                <span className="idea-title">{g.name}</span>
                <span className="pbx-hint">
                  {GROUP_HOW[g.strategy]} · {g.ring_time}s{g.strategy === "queue" ? " a try, wait up to " +
                    `${Math.round(g.max_wait / 6) / 10} min` : ""}
                  {" · then "}{g.overflow ? describeTarget(config, g.overflow) : "hang up"}
                </span>
              </div>
              <div className="pbx-chips">
                {g.members.map((m) => {
                  const out = g.strategy === "queue" && !g.signed_in.includes(m);
                  const chip = `${m} · ${extName(m)?.name}${out ? " (out)" : ""}`;
                  const cls = `pbx-chip ${extName(m)?.enabled && !out ? "" : "pbx-chip-off"}`;
                  return g.strategy === "queue" ? (
                    <button key={m} type="button" className={cls} disabled={busy}
                      title={out ? "Signed out: click to sign in" : "Signed in: click to sign out"}
                      onClick={() => send("PUT", `/queues/${g.number}/agent/${m}`, { signed_in: out },
                        `${m} signed ${out ? "in to" : "out of"} ${g.name}.`)}>{chip}</button>
                  ) : (
                    <span key={m} className={cls} title={extName(m)?.enabled ? "" : "Disabled: skipped until re-enabled"}>
                      {chip}
                    </span>
                  );
                })}
              </div>
              <div className="idea-item-foot">
                <button className="ticket-action-btn" onClick={() => setGroup({ ...g, isNew: false })}>Edit</button>
                <button
                  className="ticket-action-btn idea-delete-btn"
                  disabled={busy}
                  onClick={() => window.confirm(`Delete ring group ${g.number} (${g.name})?`) &&
                    send("DELETE", `/ringgroups/${g.number}`, null, "Ring group deleted.")}
                >Delete</button>
              </div>
            </li>
          ))}
        </ul>

        {group ? (
          <div className="idea-item idea-item-editing pbx-gap">
            <div className="idea-form-row">
              {group.isNew && (
                <input className="idea-input pbx-num-input" placeholder="Number" value={group.number}
                  title={`Leave blank for the next free number (${config.limits.group_min}-${config.limits.group_max})`}
                  onChange={(e) => setGroup({ ...group, number: e.target.value })} />
              )}
              <input className="idea-input pbx-name-input" placeholder="Group name, e.g. Sales" maxLength={40}
                value={group.name} onChange={(e) => setGroup({ ...group, name: e.target.value })} />
              <select className="idea-select pbx-select" value={group.strategy}
                onChange={(e) => setGroup({ ...group, strategy: e.target.value })}>
                <option value="ringall">Ring all</option>
                <option value="hunt">Hunt (one by one)</option>
                <option value="queue">Queue (callers wait in line)</option>
              </select>
              <label className="idea-field">
                Ring time
                <input className="idea-input pbx-num-input" type="number" min={5} max={120} value={group.ring_time}
                  onChange={(e) => setGroup({ ...group, ring_time: e.target.value })} />
                s
              </label>
            </div>
            <div className="ticket-action-label pbx-gap">Members{group.strategy === "hunt" ? " (rung in the order ticked)" : ""}</div>
            <div className="pbx-member-grid">
              {config.extensions.map((e) => (
                <label key={e.ext} className="pbx-toggle">
                  <input
                    type="checkbox"
                    checked={group.members.includes(e.ext)}
                    onChange={(ev) => setGroup({
                      ...group,
                      members: ev.target.checked ? [...group.members, e.ext] : group.members.filter((m) => m !== e.ext),
                    })}
                  />
                  {e.ext} · {e.name}
                </label>
              ))}
            </div>
            {group.strategy === "queue" && (
              <div className="idea-form-row pbx-gap">
                <select className="idea-select pbx-select" value={group.queue_order}
                  onChange={(e) => setGroup({ ...group, queue_order: e.target.value })}>
                  {Object.entries(config.queue_orders || {}).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                </select>
                <label className="idea-field">Longest wait
                  <input className="idea-input pbx-num-input" type="number" min={30} max={3600} value={group.max_wait}
                    onChange={(e) => setGroup({ ...group, max_wait: e.target.value })} /> s</label>
                <label className="idea-field">Break after a call
                  <input className="idea-input pbx-num-input" type="number" min={0} max={600} value={group.wrapup}
                    onChange={(e) => setGroup({ ...group, wrapup: e.target.value })} /> s</label>
                <label className="idea-field">Most waiting
                  <input className="idea-input pbx-num-input" type="number" min={0} max={100} value={group.max_callers}
                    onChange={(e) => setGroup({ ...group, max_callers: e.target.value })} /> (0: no limit)</label>
                <label className="pbx-toggle">
                  <input type="checkbox" checked={group.announce}
                    onChange={(e) => setGroup({ ...group, announce: e.target.checked })} /> Tell callers their place
                </label>
              </div>
            )}
            <label className="pbx-field pbx-gap">
              <span>{group.strategy === "queue" ? "After the longest wait, or with nobody signed in" : "If nobody answers"}</span>
              <TargetSelect config={config} self={group.number} value={group.overflow || ""}
                onChange={(v) => setGroup({ ...group, overflow: v })} empty="Hang up" />
            </label>
            <div className="ticket-action-buttons">
              <button className="ticket-action-btn" onClick={() => setGroup(null)}>Cancel</button>
              <button className="ticket-action-btn ticket-action-btn-primary"
                disabled={busy || !group.name.trim() || group.members.length === 0} onClick={saveGroup}>
                {group.isNew ? "Create group" : "Save group"}
              </button>
            </div>
          </div>
        ) : (
          <button className="ticket-action-btn ticket-action-btn-primary pbx-gap" onClick={() => setGroup({ ...EMPTY_GROUP, isNew: true })}>
            New ring group
          </button>
        )}
      </section>
    </>
  );
}

// Which destinations each number type can call right now, under the saved
// routing, ticks and caps, from the current rate sheets.
const COVERAGE_STATUS = { available: "Available", partly: "Partly", unavailable: "Unavailable" };

const NO_FILTERS = { destination: "", status: "", prefix: "", route: "", maxPrice: "", why: "" };

function Coverage({ apiBase, numberTypes }) {
  const [kind, setKind] = useState("international");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [f, setF] = useState(NO_FILTERS);

  const load = async () => {
    setLoading(true);
    setError("");
    const res = await fetch(`${apiBase}/api/pbx/coverage?kind=${kind}`);
    const d = await res.json().catch(() => ({}));
    setLoading(false);
    if (res.ok) setData(d); else setError(d.detail || `Error ${res.status}`);
  };

  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });
  const has = (text, q) => text.toLowerCase().includes(q.trim().toLowerCase());
  const prefix = f.prefix.trim().replace(/^\+/, "").replace(/\s/g, "");
  const max = parseFloat(f.maxPrice.replace(",", "."));
  const rows = (data?.rows || []).filter((r) =>
    (!f.destination.trim() || has(r.destination, f.destination))
    && (!f.status || (f.status === "blocked" ? r.status !== "available" : r.status === f.status))
    && (!prefix || r.all_prefixes.some((p) => p.startsWith(prefix)))
    && (!f.route || r.routes.includes(f.route))
    && (Number.isNaN(max) || (r.per_min != null && parseFloat(r.per_min) <= max))
    && (!f.why.trim() || has(r.why.join(" "), f.why)));
  const routes = [...new Set((data?.rows || []).flatMap((r) => r.routes))].sort();
  const filtered = JSON.stringify(f) !== JSON.stringify(NO_FILTERS);
  const LIMIT = 400;

  return (
    <section className="panel pbx-gap">
      <h2>Coverage</h2>
      <div className="idea-form-row">
        <select className="idea-select pbx-select" value={kind} onChange={(e) => { setKind(e.target.value); setData(null); }}>
          {Object.entries(numberTypes).map(([k, label]) => <option key={k} value={k}>{label.split(" (")[0]}</option>)}
        </select>
        <button className="ticket-action-btn ticket-action-btn-primary" disabled={loading} onClick={load}>
          {loading ? "Working it out…" : data ? "Refresh" : "Show coverage"}
        </button>
        {data && (
          <a className="ticket-action-btn" href={`${apiBase}/api/pbx/coverage.csv?kind=${kind}`}>Download every prefix (CSV)</a>
        )}
        <span className="pbx-hint">Uses the saved routing, ticks and caps, and the latest rate sheets: the same rules as real calls.</span>
      </div>
      {error && <div className="ticket-action-result ticket-action-result-error">{error}</div>}
      {data && (
        <>
          <p>
            <b>{data.totals.available} available</b>, {data.totals.partly} partly, <b>{data.totals.unavailable} unavailable</b>
            <span className="pbx-hint">
              {" "}· {data.prefixes.toLocaleString()} prefixes · {data.mode === "cheapest" ? "cheapest route" : data.mode === "default" ? "trunk order" : data.mode}
              {data.routes.length ? ` via ${data.routes.join(", ")}` : ""} · cap €{data.cap}/min
            </span>
          </p>
          <div className="idea-form-row">
            <span className="pbx-hint">
              {rows.length.toLocaleString()} of {data.rows.length.toLocaleString()} destinations
              {rows.length > LIMIT ? ` (first ${LIMIT} shown; filter to narrow)` : ""}
            </span>
            {filtered && <button className="ticket-action-btn" onClick={() => setF(NO_FILTERS)}>Clear filters</button>}
          </div>
          <table className="users-table pbx-coverage">
            <thead>
              <tr><th>Destination</th><th>Status</th><th>Prefixes</th><th>Route</th><th>€/min</th><th>Why not</th></tr>
              <tr className="pbx-filter-row">
                <th><input className="idea-input" placeholder="Filter" value={f.destination} onChange={set("destination")} /></th>
                <th>
                  <select className="idea-select" value={f.status} onChange={set("status")}>
                    <option value="">All</option>
                    <option value="available">Available</option>
                    <option value="partly">Partly</option>
                    <option value="unavailable">Unavailable</option>
                    <option value="blocked">Not fully available</option>
                  </select>
                </th>
                <th><input className="idea-input" placeholder="Starts with" value={f.prefix} onChange={set("prefix")} /></th>
                <th>
                  <select className="idea-select" value={f.route} onChange={set("route")}>
                    <option value="">All</option>
                    {routes.map((r) => <option key={r} value={r}>{r}</option>)}
                  </select>
                </th>
                <th><input className="idea-input" placeholder="Up to" inputMode="decimal" value={f.maxPrice} onChange={set("maxPrice")} /></th>
                <th><input className="idea-input" placeholder="Filter" value={f.why} onChange={set("why")} /></th>
              </tr>
            </thead>
            <tbody>
              {rows.slice(0, LIMIT).map((r) => (
                <tr key={r.destination}>
                  <td>{r.destination}</td>
                  <td><span className={`pbx-bill-status pbx-bill-${r.status === "available" ? "rated" : r.status === "partly" ? "provisional" : "unrated"}`}>
                    {COVERAGE_STATUS[r.status]}</span></td>
                  <td title={r.all_prefixes.slice(0, 20).map((p) => `+${p}`).join(", ") + (r.all_prefixes.length > 20 ? "…" : "")}>
                    {r.available}{r.blocked ? ` of ${r.available + r.blocked}` : ""}
                    <span className="pbx-hint"> (+{r.sample[0]}{r.available + r.blocked > 1 ? "…" : ""})</span>
                  </td>
                  <td>{r.routes.join(", ") || "—"}</td>
                  <td>{r.per_min ?? "—"}</td>
                  <td className="pbx-hint">{r.why.join("; ")}</td>
                </tr>
              ))}
              {!rows.length && <tr><td colSpan={6} className="panel-empty">No destinations match these filters.</td></tr>}
            </tbody>
          </table>
        </>
      )}
    </section>
  );
}
