"use client";
import { useEffect, useState } from "react";
import { Sparkles } from "lucide-react";
import { api, type ApiError, type RuleDoc } from "@/lib/api";
import { STEPS, fromDoc, type Draft, type StepId } from "@/components/app/rule-form";
import { ErrorNotice } from "@/components/app/state";

export type FromText = {
  rule: Partial<RuleDoc>;
  used: { field: string; step: StepId; label: string; quote: string }[];
  defaults: string[];
  leftovers: { quote: string; reason: string }[];
  missing: { step: StepId; text: string }[];
};

const stepLabel = (id: StepId) => STEPS.find((s) => s.id === id)?.label ?? id;

/**
 * A strategy in the client's own words, turned into builder fields.
 *
 * It fills the form and stops there: the client reviews it, chooses who acts
 * and saves. What the server did not use is listed next to what it did, so a
 * part of the sentence never disappears without a word.
 */
export function DescribeStrategy({ draft, onDraft, onStep }: {
  draft: Draft; onDraft: (d: Draft) => void; onStep: (s: StepId) => void;
}) {
  const [available, setAvailable] = useState<boolean | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);
  const [out, setOut] = useState<FromText | null>(null);
  const [before, setBefore] = useState<Draft | null>(null);

  useEffect(() => {
    void api<{ available: boolean }>("rules/from-text").then((r) => setAvailable(r.ok && r.data.available));
  }, []);

  async function submit() {
    setBusy(true); setErr(null);
    const r = await api<FromText>("rules/from-text", {
      method: "POST", body: { text }, timeoutMs: 30_000,
      timeoutMessage: "The assistant took too long. Nothing was changed. Try again, or build the rule below.",
    });
    setBusy(false);
    if (!r.ok) return setErr(r);
    const form = fromDoc(r.data.rule as RuleDoc);
    if (!form.ok) return setErr({ ok: false, status: 0, code: "NOT_SHOWN", message: form.reason });
    setBefore(draft);
    setOut(r.data);
    // Who acts on a setup and the name are the client's, never the text's.
    onDraft({ ...form.draft, name: draft.name, automationLevel: draft.automationLevel });
  }

  if (available === null) return null;
  if (!available) {
    return <p className="muted" style={{ fontSize: ".82rem" }}>Describing a strategy in words is not available right now. Build the rule below.</p>;
  }

  return (
    <section className="card" aria-labelledby="describe-title">
      <div className="card-head"><h2 id="describe-title">Describe it in words</h2></div>
      <form onSubmit={(e) => { e.preventDefault(); if (!busy && text.trim().length >= 10) void submit(); }}>
        <label className="field">
          <span>Your strategy</span>
          <textarea rows={3} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)}
            placeholder="Buy EURUSD on 1h when RSI is below 30. Risk 0.5%, stop 25 pips, target 50 pips." />
          <span className="field-note">
            Fills in the rule below for you to check. Nothing is saved or started. Your text is
            sent to our AI provider, so leave out personal details.
          </span>
        </label>
        <button className="btn" type="submit" disabled={busy || text.trim().length < 10}>
          <Sparkles className="ico" aria-hidden /> {busy ? "Reading…" : "Fill in the rule"}
        </button>
      </form>
      {err ? <ErrorNotice error={err} /> : null}
      {out ? (
        <div role="status" style={{ marginTop: "var(--sp-4)", fontSize: ".85rem", lineHeight: 1.6 }}>
          {out.missing.length ? (
            <div className="notice notice-warn">
              <p style={{ fontWeight: 600 }}>Still needed</p>
              <ul className="plain-list">
                {out.missing.map((m) => (
                  <li key={m.text}>{m.text}{" "}
                    <button type="button" className="link-sm" onClick={() => onStep(m.step)}>Go to {stepLabel(m.step)}</button></li>
                ))}
              </ul>
            </div>
          ) : null}
          {out.leftovers.length ? (
            <div className="notice notice-warn">
              <p style={{ fontWeight: 600 }}>Not used</p>
              <ul className="plain-list">
                {out.leftovers.map((l, i) => <li key={i}>“{l.quote}” <span className="muted">{l.reason}</span></li>)}
              </ul>
            </div>
          ) : null}
          <p style={{ fontWeight: 600, marginTop: "var(--sp-3)" }}>Taken from your text</p>
          <ul className="plain-list">
            {out.used.map((u, i) => (
              <li key={i}><button type="button" className="link-sm" onClick={() => onStep(u.step)}>{u.label}</button>{" "}
                <span className="muted">“{u.quote}”</span></li>
            ))}
          </ul>
          {out.defaults.length ? (
            <>
              <p style={{ fontWeight: 600, marginTop: "var(--sp-3)" }}>You did not say, so the usual value is filled in</p>
              <ul className="plain-list">{out.defaults.map((d) => <li key={d} className="muted">{d}</li>)}</ul>
            </>
          ) : null}
          {before ? (
            <button type="button" className="btn btn-ghost btn-sm" style={{ marginTop: "var(--sp-3)" }}
              onClick={() => { onDraft(before); setBefore(null); setOut(null); }}>Undo</button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
