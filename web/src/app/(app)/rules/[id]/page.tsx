"use client";
import { use, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Check, CircleAlert, Minus, Play, RefreshCw, ShieldCheck, Sparkles,
} from "lucide-react";
import { api, type ApiError, type AutomationState, type CandlesRead,
         type ConditionSpec, type CtraderStatus, type Me, type Mt5Status,
         type PreviewResult, type RuleDoc } from "@/lib/api";
import { invalidate, useRead } from "@/lib/use-api";
import { ConfirmAction } from "@/components/app/shell";
import { ErrorNotice, LicencePill, ReadPanel, Spinner, StatusPill } from "@/components/app/state";
import {
  RuleSentence, RuleTerms, humanise, type NotApplied,
} from "@/components/app/rule-summary";
import { runAutomationControl, type ControlAction, type ControlResult } from "@/components/app/automation-control";
import { TIMEFRAMES } from "@/components/app/rule-form";
import { RuleHistory } from "@/components/app/rule-history";
import { PriceChart } from "@/components/chart/price-chart";
import type { ChartMarker } from "@/components/chart/chart-data";
import { InstrumentSelect } from "@/components/app/instrument-field";

/**
 * What a preview decided, as a first-class outcome.
 *
 * HOLD and REJECT are not empty states. HOLD means the rule ran and chose not
 * to act; REJECT means it could not run at all. Rendering either as a blank
 * panel would teach the client that "nothing appeared" and "nothing would
 * happen" are the same thing, and they are not — one of them is a bug in
 * their rule.
 */
const STOPPED_BY: Record<string, string> = {
  strategy: "Your rule", risk_guard: "A risk guard", broker: "The broker",
  infrastructure: "Our systems", account: "Your account", unknown: "Not classified",
};

/** Who stopped this, said in one place. The server decides; this prints it. */
function WhyBlock({ e }: { e: NonNullable<PreviewResult["explanation"]> }) {
  return (
    <div data-testid="why-block" style={{ margin: ".7rem 0 .2rem" }}>
      <p style={{ fontWeight: 600, margin: 0 }}>{e.headline}</p>
      {e.blockedBy ? (
        <p className="muted" style={{ fontSize: ".82rem", margin: ".25rem 0 0" }}>
          Stopped by: {STOPPED_BY[e.blockedBy.category] ?? e.blockedBy.category}
          {e.blockedBy.guard ? ` · ${e.blockedBy.guard}` : ""}
          {" "}<code>{e.blockedBy.code}</code>
        </p>
      ) : null}
      <p className="dim" style={{ fontSize: ".74rem", margin: ".25rem 0 0" }}>
        Decided on {e.dataUsed.symbol ?? "—"}
        {e.dataUsed.ruleDocVersion != null ? `, rule v${e.dataUsed.ruleDocVersion}` : ""}
        {e.dataUsed.snapshotTs != null
          ? `, data from ${new Date(e.dataUsed.snapshotTs * 1000).toLocaleString()}` : ""}.
      </p>
    </div>
  );
}

function Verdict({ p, specs }: { p: PreviewResult; specs: Record<string, ConditionSpec> | null }) {
  const v = p.decision.verdict;
  const kind = v === "BUY" || v === "SELL" ? v.toLowerCase()
    : v === "REJECT" ? "reject" : v === "CLOSE" ? "close" : "hold";
  const cls = v === "BUY" ? "verdict-buy" : v === "SELL" ? "verdict-sell"
    : v === "CLOSE" ? "verdict-close"
    : v === "REJECT" ? "verdict-reject" : "verdict-hold";

  const headline = p.wouldTrade ? "SETUP" : v === "REJECT" ? "REJECT" : v;
  const note = p.wouldTrade
    ? `On this snapshot the rule would open a ${v} position. This preview placed nothing.`
    : v === "REJECT"
      ? `This rule could not run${p.decision.refusalCode ? ` (${p.decision.refusalCode})` : ""}. No order would be placed.`
      : "The rule ran and chose not to act. No order would be placed.";

  const met = p.decision.conditions.filter((c) => c.passed === true).length;
  const unknown = p.decision.conditions.filter((c) => c.passed === null).length;

  return (
    <div style={{ marginTop: ".9rem" }}>
      <div className="verdict-banner" data-kind={kind}>
        <div className="vb-body" style={{ flex: 1 }}>
          {/* `.verdict` marks a rendered decision. It appears only when one
              exists, which is what separates "no setup" from "no data". */}
          <p className={`verdict ${cls}`}>
            {headline}
            {p.wouldTrade ? <span className="muted" style={{ fontSize: "1rem" }}> · {v}</span> : null}
          </p>
          <p className="vb-note">{note}</p>
        </div>
        <div style={{ textAlign: "right", flex: "none" }}>
          <div className="label-xs">Conditions met</div>
          <div className="mono" style={{ fontSize: "1.1rem", fontWeight: 650 }}>
            {met}/{p.decision.conditions.length}
          </div>
          {unknown ? <div className="cond-unknown" style={{ fontSize: ".72rem" }}>{unknown} unknown</div> : null}
        </div>
      </div>

      {p.explanation ? <WhyBlock e={p.explanation} /> : null}

      <p className="muted" style={{ fontSize: ".85rem", margin: ".7rem 0 .3rem" }}>
        {p.decision.reason}
      </p>

      <div>
        {p.decision.conditions.map((c, i) => (
          <div className="cond-row" key={i}>
            <span className="cond-mark"
                  data-r={c.passed === true ? "pass" : c.passed === false ? "fail" : "unknown"}
                  aria-hidden>
              {c.passed === true ? <Check style={{ width: 12, height: 12 }} />
                : c.passed === false ? <Minus style={{ width: 12, height: 12 }} />
                : "?"}
            </span>
            <span style={{ flex: 1, minWidth: 0 }}>
              <span className="cond-name">{humanise(c.id)}</span>{" "}
              <span className={
                c.passed === true ? "cond-pass" : c.passed === false ? "cond-fail" : "cond-unknown"
              } style={{ fontSize: ".78rem", fontWeight: 600 }}>
                {c.passed === true ? "met" : c.passed === false ? "not met" : "unknown"}
              </span>
              <span className="cond-detail" style={{ display: "block" }}>{c.detail}</span>
              {specs?.[c.id]?.doc ? (
                <span className="dim" style={{ fontSize: ".74rem" }}>{specs[c.id].doc}</span>
              ) : null}
            </span>
          </div>
        ))}
      </div>

      {/* "unknown" is never folded into "not met". A condition that could not
          be computed is a different fact from one that was computed as false. */}
      {unknown ? (
        <p className="notice" style={{ fontSize: ".8rem" }}>
          {unknown} condition{unknown === 1 ? "" : "s"} could not be computed on
          this data — usually too little history. The engine treats unknown as
          unknown rather than as false.
        </p>
      ) : null}
    </div>
  );
}

export default function RuleDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const rule = useRead<{ rule: RuleDoc; notApplied?: NotApplied[] }>(
    `rules/${id}`);
  const me = useRead<Me>("me");
  const ct = useRead<CtraderStatus>("ctrader/status");
  const mt5 = useRead<Mt5Status>("mt5/status");
  const auto = useRead<AutomationState>("automation", 30_000);

  const [specs, setSpecs] = useState<Record<string, ConditionSpec> | null>(null);
  const [problems, setProblems] = useState<string[] | null>(null);
  const [actErr, setActErr] = useState<ApiError | null>(null);
  const [bars, setBars] = useState<CandlesRead | null>(null);
  const [barsErr, setBarsErr] = useState<ApiError | null>(null);
  const [symbol, setSymbol] = useState("");
  const [timeframe, setTimeframe] = useState("");
  const [preview, setPreview] = useState<PreviewResult | null>(null);
  const [previewErr, setPreviewErr] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  // What the last control did; kept here because a successful Stop removes the
  // button that was pressed, and its sentence must not go with it.
  const [controlResult, setControlResult] = useState<ControlResult | null>(null);

  useEffect(() => {
    void api<{ conditions: Record<string, ConditionSpec> }>("conditions")
      .then((r) => { if (r.ok) setSpecs(r.data.conditions); });
  }, []);

  const doc = rule.result?.ok ? rule.result.data.rule : null;
  const licence = me.result?.ok ? me.result.data.licence.state : undefined;
  // From the server, never derived here. While `me` is still in flight the
  // answer is unknown, and unknown renders as "not yet" rather than as a
  // refusal — an activation control offered before the server has spoken
  // would be a guess, and a refusal shown instead of a wait would be a lie.
  // `?? null`, because a body without an `execution` key yields undefined and
  // the branch below would then read a property off it and take the page
  // down. A response missing the field is a response that has not told us
  // what this account may do, which is the same answer as "still asking".
  const exec = (me.result?.ok ? me.result.data.execution : null) ?? null;
  const activationRefusal = exec?.activationRefusal ?? null;
  // `ctrader/status`'s own `selected` is cTrader-only — it keeps reporting
  // whatever cTrader account a client selected before switching to MT5,
  // because activate() never touches that stored selection (see
  // mt5_link.py). A client whose active broker is MT5 must read the MT5
  // sentinel instead, exactly like the panic button's own fallback
  // (api.py's ctid resolution): prefer `mt5/status` whenever it says MT5 is
  // the current broker, and fall back to the cTrader read otherwise.
  const mt5Status = mt5.result?.ok ? mt5.result.data : null;
  const ctSelected = ct.result?.ok ? ct.result.data.selected : null;
  const selected = mt5Status?.isCurrentBroker
    ? (mt5Status.mode === "demo" || mt5Status.mode === "live"
        ? { ctid: "mt5" as const, mode: mt5Status.mode }
        : null)
    : ctSelected;
  const isDemo = selected?.mode === "demo";
  const running = auto.result?.ok ? auto.result.data : null;
  const runningThis = running?.state !== "stopped" && running?.ruleDocId === id;
  const ruleSymbols = (doc?.symbols as string[] | undefined) ?? [];
  const sym = symbol || ruleSymbols[0] || "";
  const tf = timeframe || String(doc?.timeframe ?? "1h");
  // The evaluator refuses a snapshot whose timeframe is not the rule's, so a
  // mismatch is flagged here rather than delivered as a puzzling REJECT.
  const tfMismatch = !!doc && tf !== String(doc.timeframe);

  async function validate() {
    setBusy(true); setActErr(null);
    const r = await api<{ valid: boolean; problems: string[] }>(
      `rules/${id}/validate`, { method: "POST" });
    setBusy(false);
    if (!r.ok) return setActErr(r);
    setProblems(r.data.problems);
  }

  async function activate() {
    setActErr(null);
    const r = await api(`rules/${id}/activate`, { method: "POST" });
    if (!r.ok) { setActErr(r); return `${r.code}`; }
    void rule.reload();
    invalidate("rules", "me");
    return "Activated";
  }

  /**
   * Edit a frozen rule by opening the next version as a draft.
   *
   * The page has told the reader for weeks that "editing it creates a new
   * version as a draft, and the running version keeps its terms", and there
   * was no way to do it. `POST rules/{id}/version` has existed and been
   * tested the whole time; nothing in web/src called it. A screen that
   * describes an action it does not offer is worse than one that offers
   * nothing, because the reader goes looking for the control and concludes
   * the product is broken.
   *
   * What the server does, and why the copy below says what it says:
   * `store.next_version` writes the draft over the CURRENT pointer, so this
   * page will show the draft from here on. The frozen version stays at its
   * own key and automation keeps running it — stopping somebody's live rule
   * because they opened an editor would be the real damage.
   */
  async function newVersion() {
    setActErr(null);
    const r = await api<{ rule: RuleDoc }>(`rules/${id}/version`, { method: "POST" });
    if (!r.ok) { setActErr(r); return `${r.code}`; }
    void rule.reload();
    invalidate("rules");
    // Straight into the editor. Opening a draft and then leaving the reader
    // on a read-only page is the dead end this control exists to remove,
    // wearing a different coat.
    router.push(`/rules/${id}/edit`);
    return `Draft v${r.data.rule.version} opened`;
  }

  /**
   * Fetch real bars, then evaluate against exactly those.
   *
   * The two steps are kept apart on screen because they fail differently. If
   * the candles request fails, the preview is NOT run and no verdict is
   * shown: a HOLD rendered over a failed market read would say "no setup"
   * about data nobody ever received.
   */
  async function loadBars() {
    setBusy(true); setBarsErr(null); setBars(null); setPreview(null);
    const q = new URLSearchParams({ symbol: sym, timeframe: tf, limit: "300" });
    const r = await api<CandlesRead>(`accounts/${selected!.ctid}/candles?${q.toString()}`);
    setBusy(false);
    if (!r.ok) return setBarsErr(r);
    setBars(r.data);
  }

  async function runPreview() {
    if (!bars || bars.status !== "ok" || !bars.candles?.length) return;
    setBusy(true); setPreviewErr(null); setPreview(null);
    // ts comes from the DATA, not from this browser's clock: the snapshot
    // must describe the moment those bars describe, or every session and
    // weekday condition answers a question about now instead of about them.
    const last = bars.candles[bars.candles.length - 1];
    const ts = typeof last.time === "number" ? last.time : Math.floor(Date.now() / 1000);
    const r = await api<PreviewResult>(`rules/${id}/preview`, {
      method: "POST",
      body: {
        snapshot: {
          candles: bars.candles.map(({ open, high, low, close }) => ({ open, high, low, close })),
          ts, symbol: bars.symbol, timeframe: bars.timeframe,
        },
      },
    });
    setBusy(false);
    if (!r.ok) return setPreviewErr(r);
    setPreview(r.data);
  }

  async function control(action: ControlAction) {
    setControlResult(null);
    const res = await runAutomationControl(action, {
      ruleDocId: action === "start" ? id : undefined, reload: auto.reload,
    });
    setControlResult(res);
    return "";
  }

  if (rule.result && !rule.result.ok) {
    return <main><h1>Rule</h1><ErrorNotice error={rule.result} /></main>;
  }
  if (!doc) return <main><h1>Rule</h1><Spinner /></main>;

  const statePill =
    doc.state === "active" ? "pill pill-ok"
      : doc.state === "draft" ? "pill pill-accent" : "pill pill-muted";

  return (
    <main>
      <div className="page-head">
        <div style={{ minWidth: 0 }}>
          <h1>{doc.name || "(untitled)"}</h1>
          <span className="btn-row" style={{ marginTop: ".35rem" }}>
            <span className={statePill}>{doc.state}</span>
            <span className="pill pill-muted mono">v{doc.version}</span>
            {runningThis ? <span className="pill pill-accent">automation {running?.state}</span> : null}
          </span>
        </div>
        <span className="btn-row">
          <button className="btn btn-ghost" onClick={validate} disabled={busy}>
            <ShieldCheck className="ico" aria-hidden /> Check this rule
          </button>
        </span>
      </div>

      <RuleSentence doc={doc} specs={specs} />

      {problems !== null ? (
        problems.length ? (
          <div className="notice notice-error" role="alert">
            <div className="notice-head"><strong>Not valid yet</strong></div>
            <ul className="problems">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
          </div>
        ) : (
          <div className="notice notice-accent" role="status">
            <span className="pill pill-ok">Valid</span>{" "}
            Every field passes the server&rsquo;s own validation.
          </div>
        )
      ) : null}

      <div className="grid grid-main" style={{ marginTop: ".85rem" }}>
        {/* ── preview: the centre of the page ───────────────────────── */}
        <section className="card">
          <div className="card-head">
            <h2 style={{ display: "flex", alignItems: "center", gap: ".4rem" }}>
              <Sparkles className="ico" aria-hidden style={{ width: 15, height: 15 }} />
              Preview a decision
            </h2>
          </div>
          <p className="muted" style={{ fontSize: ".82rem", marginBottom: ".7rem" }}>
            Read-only. Bars are fetched from your connected account and the rule
            is evaluated against exactly those — nothing is placed, no order is
            created, and nothing is written to the execution journal.
          </p>

          {!selected ? (
            <div className="notice">
              <p>Select a cTrader account to fetch market data.</p>
              <a className="btn btn-sm" href="/accounts">Accounts</a>
            </div>
          ) : (
            <>
              <div className="grid grid-2">
                <label className="field"><span>Instrument</span>
                  <InstrumentSelect symbol={sym}><select value={sym} onChange={(e) => { setSymbol(e.target.value); setBars(null); setPreview(null); }}>
                    {ruleSymbols.map((s) => <option key={s} value={s}>{s}</option>)}
                  </select></InstrumentSelect></label>
                <label className="field"><span>Timeframe</span>
                  <select value={tf} onChange={(e) => { setTimeframe(e.target.value); setBars(null); setPreview(null); }}>
                    {TIMEFRAMES.map((t) => <option key={t} value={t}>{t}</option>)}
                  </select>
                  {tfMismatch ? (
                    <span className="field-note" style={{ color: "var(--a4t-short)" }}>
                      This rule runs on {String(doc.timeframe)}. Previewing on
                      another timeframe will be refused.
                    </span>
                  ) : null}
                </label>
              </div>
              <p className="dim" style={{ fontSize: ".75rem", marginBottom: ".6rem" }}>
                Account <span className="mono">#{selected.ctid}</span> ({selected.mode})
              </p>

              <div className="btn-row">
                <button className="btn btn-ghost" onClick={loadBars} disabled={busy || !sym}>
                  <RefreshCw className="ico" aria-hidden />
                  {busy && !bars ? "Fetching…" : "Fetch market data"}
                </button>
                <button className="btn" onClick={runPreview}
                        disabled={busy || !bars || bars.status !== "ok" || !bars.candles?.length}>
                  {busy && bars ? "Evaluating…" : "Preview"}
                </button>
              </div>

              {/* A failed market read is shown as a failed market read. The
                  preview is not run, so no verdict can be mistaken for one
                  reached on data that never arrived. */}
              {barsErr ? <ErrorNotice error={barsErr} onRetry={loadBars} /> : null}
              {bars && bars.status !== "ok" ? (
                <ReadPanel read={bars}><span /></ReadPanel>
              ) : null}

              {/* The chart draws EXACTLY the bars the preview will evaluate.
                  Not a separate fetch — one read, shown and judged, so a
                  verdict can never be about data the reader is not looking
                  at. The marker sits on the bar the snapshot is stamped
                  with. */}
              {bars?.status === "ok" && bars.candles?.length ? (
                <div style={{ marginTop: ".8rem" }}>
                  <PriceChart
                    candles={bars.candles}
                    symbol={bars.symbol}
                    timeframe={bars.timeframe}
                    markers={
                      preview && typeof bars.candles[bars.candles.length - 1]?.time === "number"
                        ? [{
                            time: bars.candles[bars.candles.length - 1].time as number,
                            label: `Evaluated here — ${preview.decision.verdict}`,
                            tone: preview.decision.verdict === "BUY" ? "long"
                              : preview.decision.verdict === "SELL" ? "short" : "neutral",
                          } satisfies ChartMarker]
                        : []
                    }
                  />
                </div>
              ) : null}

              {bars?.status === "ok" ? (
                <p className="dim" style={{ marginTop: ".6rem", fontSize: ".75rem" }}>
                  {/* Source and as-of, on screen. Numbers without a time are a
                      screenshot, not data. */}
                  Source: cTrader account <span className="mono">#{bars.accountId}</span> ·{" "}
                  {bars.count} bars of {bars.symbol} {bars.timeframe}
                  {bars.count !== bars.requested ? ` (asked for ${bars.requested})` : ""} ·{" "}
                  as of{" "}
                  <span className="mono">
                    {typeof bars.candles?.[bars.candles.length - 1]?.time === "number"
                      ? new Date(bars.candles[bars.candles.length - 1].time! * 1000).toISOString()
                      : "unknown"}
                  </span>
                </p>
              ) : null}

              {previewErr ? <ErrorNotice error={previewErr} /> : null}
              {preview ? <Verdict p={preview} specs={specs} /> : null}
            </>
          )}
        </section>

        <div>
          {/* ── activation ──────────────────────────────────────────── */}
          <section className="card">
            <div className="card-head">
              <h2>Activation</h2>
              <LicencePill state={licence} />
            </div>
            {doc.state === "draft" ? (
              !exec ? (
                /* Still asking. Neither offering the control nor refusing:
                   one would be a guess and the other a lie. */
                <p className="muted" style={{ fontSize: ".85rem" }}>
                  Checking what this account may do&hellip;
                </p>
              ) : exec.canActivate !== true ? (
                /* Refused, in the server's words rather than a rule this
                   component invented.
                   It used to read `licence !== "active"`, which is a stricter
                   test than the server applies and dead-ended the entire free
                   tier: a demo client could build a rule and never activate
                   it, so they could never start anything. Activation records
                   terms; it does not trade. Only a WITHDRAWN licence stops
                   it, and the server is the one that says so. */
                <div className="notice notice-warn">
                  <p>{activationRefusal ?? "This account cannot activate rules."}</p>
                  <a className="btn btn-sm btn-ghost" href="/license">See your licence</a>
                </div>
              ) : (
                <div className="btn-row">
                  <ConfirmAction
                    label="Activate this rule"
                    question="Activate and freeze this version?"
                    onConfirm={activate}
                  />
                  {/* A draft could be looked at and never changed. Editing is
                      the quieter action here: activation is what this card is
                      for. */}
                  <Link className="btn btn-ghost" href={`/rules/${id}/edit`}>
                    Edit draft
                  </Link>
                </div>
              )
            ) : (
              <>
                <p className="muted" style={{ fontSize: ".85rem" }}>
                  This rule is {doc.state}. An active rule is frozen — editing
                  it creates a new version as a draft, and the running version
                  keeps its terms.
                </p>
                {/* OFFERED ONLY WHERE THE SENTENCE ABOVE IS TRUE.
                    An archived rule is also "not draft", and opening a new
                    version of something the client has put away is not what
                    that sentence describes. */}
                {doc.state === "active" || doc.state === "paused" ? (
                  <ConfirmAction
                    label={`Edit as v${(doc.version ?? 1) + 1}`}
                    question={
                      runningThis
                        ? `Open v${(doc.version ?? 1) + 1} as a draft? `
                          + `v${doc.version} keeps running until you activate it.`
                        : `Open v${(doc.version ?? 1) + 1} as a draft? `
                          + `v${doc.version} keeps its terms.`
                    }
                    onConfirm={newVersion}
                  />
                ) : null}
              </>
            )}
            {actErr ? <ErrorNotice error={actErr} /> : null}
          </section>

          {/* ── automation ──────────────────────────────────────────── */}
          <section className="card">
            <div className="card-head">
              <h2 style={{ display: "flex", alignItems: "center", gap: ".4rem" }}>
                <Play className="ico" aria-hidden style={{ width: 14, height: 14 }} />
                Automation
              </h2>
              <StatusPill mode={selected?.mode} />
            </div>
            {!selected ? (
              <div className="notice">
                <p>Select a cTrader account first.</p>
                <a className="btn btn-sm btn-ghost" href="/accounts">Accounts</a>
              </div>
            ) : !isDemo ? (
              /* Not demo — no control that could start trading is rendered at
                 all. The backend refuses it too; this only avoids offering it. */
              <div className="notice notice-warn" role="alert">
                <p style={{ display: "flex", gap: ".4rem" }}>
                  <CircleAlert className="ico" aria-hidden style={{ width: 15, height: 15, flex: "none" }} />
                  The selected account is not a demo account. Automation runs on
                  demo accounts only.
                </p>
              </div>
            ) : (
              <>
                <p className="muted" style={{ fontSize: ".83rem", marginBottom: ".6rem" }}>
                  Demo account <span className="mono">#{selected.ctid}</span> ·{" "}
                  <strong style={{ color: "var(--a4t-text)" }}>{running?.state ?? "unknown"}</strong>
                </p>
                <div className="btn-row">
                  {running?.state === "stopped" || !runningThis ? (
                    <ConfirmAction
                      label="Start on demo"
                      question="Start automation for this rule?"
                      /* THE SERVER DECIDES, NOT THIS COMPONENT.
                         This read `licence !== "active"` — the same stricter
                         test that had already been found and removed from the
                         ACTIVATION block twenty lines above, and left behind
                         here by that fix. Demo automation is free: a client
                         with no licence is `free_demo` and the server answers
                         canAutomate: true for them. So this screen refused
                         with "An active licence is required" while the
                         dashboard's Start button, reading the same account,
                         was enabled and worked. Two screens in one product
                         disagreeing about whether somebody may start, and the
                         one that said no is the one you reach from the rule. */
                      disabled={doc.state !== "active" || !exec?.canAutomate}
                      disabledReason={doc.state !== "active"
                        ? "Activate the rule first"
                        : !exec?.canAutomate
                          ? exec?.message ?? "Access is being checked"
                          : undefined}
                      onConfirm={() => control("start")}
                    />
                  ) : null}
                  {/* Same sentence as the dashboard's Pause. A pause ends
                      the loop, so an open position keeps only the stop-loss
                      the broker already holds. */}
                  {runningThis && running?.state === "running" ? (
                    <ConfirmAction label="Pause"
                                   question="Pause automation? Anything already open stops being managed too — it keeps only the stop-loss your broker holds."
                                   onConfirm={() => control("pause")} />
                  ) : null}
                  {runningThis && running?.state === "paused" ? (
                    <ConfirmAction label="Resume" question="Resume automation?"
                                   onConfirm={() => control("resume")} />
                  ) : null}
                  {/* Same sentence as the dashboard's Stop, and for the same
                      reason: a client must know what a control does not do
                      before they press it, not from the outcome line
                      afterwards. */}
                  {runningThis && running?.state !== "stopped" ? (
                    <ConfirmAction label="Stop" danger
                                   question="Stop automation? Anything already open stays at your broker — this closes nothing."
                                   onConfirm={() => control("stop")} />
                  ) : null}
                </div>
                {controlResult ? (
                  <p
                    role={controlResult.ok ? "status" : "alert"}
                    data-control-result={controlResult.ok ? "ok" : "error"}
                    className={controlResult.ok ? "muted" : "notice notice-error"}
                    style={{ marginTop: "var(--sp-2)", fontSize: ".85rem" }}
                  >
                    {controlResult.text}
                  </p>
                ) : null}
              </>
            )}
          </section>
        </div>
      </div>

      {/* ── the complete document ──────────────────────────────────── */}
      <section className="card" style={{ marginTop: ".85rem" }}>
        <div className="card-head">
          <h2>Rule terms</h2>
          <span className="dim" style={{ fontSize: ".75rem" }}>
            Every field, including the ones left at their default
          </span>
        </div>
        <RuleTerms doc={doc} specs={specs}
                   notApplied={rule.result?.ok
                     ? rule.result.data.notApplied ?? [] : null} />
      </section>

      <RuleHistory id={id} onChanged={() => void rule.reload()} />
    </main>
  );
}
