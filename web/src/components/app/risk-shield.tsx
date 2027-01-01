"use client";
import { useState } from "react";
import { api, type ApiError } from "@/lib/api";
import { useRead } from "@/lib/use-api";
import { ErrorNotice, Spinner } from "@/components/app/state";

type Key = "dailyLossPercent" | "accountLossPercent" | "maxConsecutiveLosses" | "exposureAlertPercent";
type Limits = Record<Key, number>;
export type Shield = {
  account: string;
  limits: Limits;
  bounds: Record<Key, { min: number; max: number }>;
  halt: { code: string; reason: string; at?: number | null; canResume: boolean } | null;
};

const FIELDS: { key: Key; label: string; note: string; step: number }[] = [
  { key: "dailyLossPercent", label: "Daily loss limit (%)", step: 0.1,
    note: "New trades stop until 00:00 UTC. Open losses count." },
  { key: "accountLossPercent", label: "Account loss limit (%)", step: 0.5,
    note: "Measured from the highest balance. New trades stop until you resume." },
  { key: "maxConsecutiveLosses", label: "Losing trades in a row", step: 1,
    note: "New trades stop until 00:00 UTC." },
  { key: "exposureAlertPercent", label: "Open risk alert (%)", step: 0.5,
    note: "A notification only. It does not stop trading." },
];

/** What is wrong with one typed value, or null. The server checks it again. */
function problem(key: Key, text: string, { min, max }: { min: number; max: number }): string | null {
  const value = Number(text);
  if (text.trim() === "" || !Number.isFinite(value) || value < min || value > max) {
    return `Enter a number from ${min} to ${max}.`;
  }
  return key === "maxConsecutiveLosses" && !Number.isInteger(value) ? "Enter a whole number." : null;
}

function accountName(account: string): string {
  if (account.startsWith("mt5:")) return `MT5 ${account.slice(4).replace("@", " on ")}`;
  return account === "default" ? "your account" : `account ${account}`;
}

export function RiskShield() {
  const r = useRead<Shield>("risk/shield", 30_000);
  const d = r.result?.ok ? r.result.data : null;
  const [draft, setDraft] = useState<Partial<Record<Key, string>>>({});
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  async function send(path: string, method: "PUT" | "POST", body?: Limits) {
    setBusy(true); setError(null); setSaved(false);
    const res = await api<Shield>(path, { method, body });
    if (res.ok) {
      if (method === "PUT") { setDraft({}); setSaved(true); }
      await r.reload();
    } else setError(res);
    setBusy(false);
  }

  if (!d) {
    return (
      <section className="card">
        <div className="card-head"><h2>Loss limits</h2></div>
        {r.result && !r.result.ok
          ? <><p className="muted">Your limits could not be read. New trades stay blocked until they can.</p>
              <ErrorNotice error={r.result} onRetry={r.reload} /></>
          : <Spinner />}
      </section>
    );
  }

  const text = (key: Key) => draft[key] ?? String(d.limits[key]);
  const problems = Object.fromEntries(
    FIELDS.map(({ key }) => [key, problem(key, text(key), d.bounds[key])])) as Record<Key, string | null>;
  const changed = FIELDS.some(({ key }) => draft[key] !== undefined && Number(draft[key]) !== d.limits[key]);
  const invalid = FIELDS.some(({ key }) => problems[key]);

  return (
    <section className="card" aria-labelledby="risk-shield-title">
      <div className="card-head">
        <h2 id="risk-shield-title">Loss limits</h2>
        <span className="muted">{accountName(d.account)}</span>
      </div>
      {d.halt ? (
        <div className="notice notice-error" role="alert" style={{ marginBottom: "1rem" }}>
          <p style={{ fontWeight: 600 }}>Trading is paused</p>
          <p>{d.halt.reason.charAt(0).toUpperCase() + d.halt.reason.slice(1)}. You can still close positions and change stops.</p>
          {d.halt.canResume ? (
            <>
              <p className="muted">If you resume, the next loss is measured from today&apos;s balance.</p>
              <button className="btn btn-sm" disabled={busy}
                onClick={() => void send("risk/shield/resume", "POST")}>Resume trading</button>
            </>
          ) : null}
        </div>
      ) : (
        <p className="muted">New trades are allowed. When a limit is reached they stop. Open positions are not closed.</p>
      )}
      <form noValidate onSubmit={(e) => {
        e.preventDefault();
        if (changed && !invalid && !busy) {
          void send("risk/shield", "PUT",
            Object.fromEntries(FIELDS.map(({ key }) => [key, Number(text(key))])) as Limits);
        }
      }}>
        <div className="grid grid-2">
          {FIELDS.map(({ key, label, note, step }) => (
            <label className="field" key={key}>
              <span>{label}</span>
              <input type="number" inputMode="decimal" step={step}
                min={d.bounds[key].min} max={d.bounds[key].max} value={text(key)}
                aria-invalid={problems[key] ? true : undefined} aria-describedby={`shield-${key}`}
                onChange={(e) => { setSaved(false); setDraft({ ...draft, [key]: e.target.value }); }} />
              <span className="field-note" id={`shield-${key}`}>{problems[key] ?? note}</span>
            </label>
          ))}
        </div>
        {error ? <ErrorNotice error={error} /> : null}
        <button className="btn btn-primary" type="submit" disabled={busy || !changed || invalid}>
          {busy ? "Saving…" : "Save limits"}
        </button>
        {saved ? <span className="muted" role="status"> Saved.</span> : null}
      </form>
    </section>
  );
}
