"use client";
import { InstrumentArt, InstrumentCard } from "@/components/app/instrument-art";
import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  api, type ApiError, type AutomationState, type CtraderStatus, type Me,
  type MinLotRead, type Mt5Status, type RiskPreviewRead, type RuleDoc, type RuleSummary,
  type SetupLibrary, type SetupResult,
} from "@/lib/api";
import { invalidate, useRead } from "@/lib/use-api";
import { useDebounced } from "@/lib/use-debounced";
import { ConfirmAction } from "@/components/app/shell";
import { fireStartConfetti } from "@/components/app/start-confetti";
import { AUTOMATION_LEVELS } from "@/components/app/plain";
import { SetupBacktest } from "@/components/app/setup-backtest";
import { ErrorNotice, Spinner } from "@/components/app/state";
import { SegmentedControl } from "@/components/app/segmented";
import { SetupSummary } from "@/components/app/setup-summary";
import { CurrencyTicker } from "@/components/app/currency-ticker";
import { groupByFamily } from "../rules/new/strategy/catalog";
import { StrategyStep } from "./strategy-step";
import {
  DAILY_LOSS_CEILING, EMPTY_CHOICE, LIVE_RISK_CAP, RISK_PICKS, ROW_LIMIT,
  TIMEFRAME_CHOICES, accountAction, atrDefaults, minLotNotice, minLotPath, mt5TimeframeWarning,
  riskAmounts, riskPreviewPath, riskPreviewView, setupPayload, stepBlock, stopNotice, symbolView,
  type TradeChoice,
} from "./trade-model";

/**
 * Automation setup, one step at a time: symbols, strategy, risk, account, review.
 *
 * Nothing here decides that live may run. The account step shows the server's
 * state (request access, or waiting), and Start posts one body to
 * /automation/setup, which refuses the start again if the gate is closed.
 * No strategy card shows a result. There is no published backtest.
 */

const STEPS = ["Symbols", "Strategy", "Risk", "Account", "Review"] as const;
const pct = (v: string) => (v.trim() === "" ? "" : `${v.trim()}%`);

export default function TradePage() {
  const lib = useRead<SetupLibrary>("automation/setup");
  const accounts = useRead<CtraderStatus>("ctrader/status");
  const mt5 = useRead<Mt5Status>("mt5/status", 30_000);
  const me = useRead<Me>("me");
  const auto = useRead<AutomationState>("automation", 30_000);
  const broker = useRead<SymbolsReadish>("symbols", 30_000);
  const myRules = useRead<{ rules: RuleSummary[] }>("rules");

  const [step, setStep] = useState(0);
  const [c, setC] = useState<TradeChoice>(EMPTY_CHOICE);
  const [family, setFamily] = useState("all");
  const [open, setOpen] = useState("");
  const [err, setErr] = useState<ApiError | null>(null);
  const [note, setNote] = useState("");
  const [pickErr, setPickErr] = useState<ApiError | null>(null);
  const [query, setQuery] = useState("");
  const [symClass, setSymClass] = useState("all");
  const [showAll, setShowAll] = useState(false);
  const [tab, setTab] = useState<"ready" | "mine">("ready");
  const [methodErr, setMethodErr] = useState<ApiError | null>(null);
  // True once the client has typed in the stop or target, or taken the wider
  // stop the warning offers. From then on no default is ever written over them.
  // A ref as well as state: the effects below read it at the moment they run.
  const [stopsEdited, setStopsEdited] = useState(false);
  const editedRef = useRef(false);
  const set = <K extends keyof TradeChoice>(k: K, v: TradeChoice[K]) =>
    setC((x) => ({ ...x, [k]: v }));
  const setStops = (stop: string, target: string) => {
    editedRef.current = true;
    setStopsEdited(true);
    setC((x) => ({ ...x, stopLossPips: stop, takeProfitPips: target }));
  };

  const status = mt5.result?.ok && accounts.result?.ok ? accounts.result.data : null;
  const mt5Status = mt5.result?.ok ? mt5.result.data : null;
  const mt5Active = mt5Status?.isCurrentBroker === true;
  const execution = me.result?.ok ? me.result.data.execution : null;
  const action = accountAction(c.account, { status, execution, mt5: mt5Status });
  // Hidden only when the server says live is closed; while that is unknown the
  // choice stays, so a failed read never removes an option that may be real.
  // MT5 never offers live either way — this deployment's MT5 activation path
  // never verifies anything but a demo account, so there is no live MT5
  // state for this wizard to ever show as a real option.
  const liveOffered = execution?.liveExecutionEnabled !== false && !mt5Active;
  const tfWarning = mt5Active
    ? mt5TimeframeWarning(c.timeframe, mt5Status?.eaTimeframeMinutes) : null;
  const amounts = riskAmounts({
    accountSize: c.capitalAllocated, riskPercent: c.riskPercent,
    dailyLossPercent: c.dailyLossPercent,
  });
  const minLot = useRead<MinLotRead>(useDebounced(
    step >= 2 ? minLotPath(c) : null, 400));
  const lotNotice = minLot.result?.ok ? minLotNotice(minLot.result.data, c) : null;
  const stopWarn = minLot.result?.ok ? stopNotice(minLot.result.data, c) : null;
  const riskPreview = useRead<RiskPreviewRead>(useDebounced(
    step >= 4 ? riskPreviewPath(c, stopsEdited ? "client" : "default") : null, 400));
  const riskPreviewPanel = riskPreview.result?.ok
    ? riskPreviewView(riskPreview.result.data, c) : null;
  const defaults = !stopsEdited && minLot.result?.ok
    ? atrDefaults(minLot.result.data, c) : null;
  const defStop = defaults ? String(defaults.stop) : null;
  const defTarget = defaults ? String(defaults.target) : null;
  // Another instrument or timeframe makes the prefilled numbers stale, so an
  // untouched pair goes back to the starting point until the new reading comes.
  useEffect(() => {
    if (editedRef.current) return;
    setC((x) => (x.stopLossPips === EMPTY_CHOICE.stopLossPips
      && x.takeProfitPips === EMPTY_CHOICE.takeProfitPips ? x
      : { ...x, stopLossPips: EMPTY_CHOICE.stopLossPips,
          takeProfitPips: EMPTY_CHOICE.takeProfitPips }));
  }, [c.symbol, c.timeframe]);
  useEffect(() => {
    if (editedRef.current || defStop === null || defTarget === null) return;
    setC((x) => (x.stopLossPips === defStop && x.takeProfitPips === defTarget ? x
      : { ...x, stopLossPips: defStop, takeProfitPips: defTarget }));
  }, [defStop, defTarget]);
  const running = auto.result?.ok && auto.result.data.state === "running";
  const catalogue = lib.result?.ok ? lib.result.data : null;
  const strategies = useMemo(() => catalogue?.strategies ?? [], [catalogue]);
  const groups = useMemo(() => groupByFamily(strategies), [strategies]);
  const shown = family === "all" ? groups : groups.filter((g) => g.family === family);
  const overLiveCap = Number(c.riskPercent) > LIVE_RISK_CAP;
  const catalog = broker.result?.ok ? broker.result.data : null;
  const watch = catalog?.accountId === "mt5" && catalog.status === "ok" ? catalog.symbols : null;
  const watchWarning = mt5Active && c.symbol && !watch?.some((s) => s.id === c.symbol && s.tradeable)
    ? "Choose an available instrument from MT5 Market Watch." : null;
  const view = symbolView(mt5Active
    ? { connected: !!watch, status: "ok", symbols: watch ?? [] }
    : catalog?.accountId === "mt5" ? null : catalog, query, symClass, showAll);
  const myMethods = (myRules.result?.ok ? myRules.result.data.rules : [])
    .filter((r) => !r.strategy && (r.entryConditions ?? 0) > 0);
  const shownReasons = [...new Set(view.rows.filter((r) => !r.tradeable && r.reason)
    .map((r) => r.reason as string))];
  const block = watchWarning ?? stepBlock(step, c);
  const levelLabel = AUTOMATION_LEVELS.find((l) => l.id === c.level)?.label;

  async function pickMethod(r: RuleSummary) {
    setMethodErr(null);
    const res = await api<{ rule: RuleDoc }>(`rules/${encodeURIComponent(r.ruleDocId)}`);
    if (!res.ok) return setMethodErr(res);
    const d = res.data.rule as Record<string, unknown>;
    setC((x) => ({
      ...x, strategy: null,
      custom: { ruleDocId: r.ruleDocId, name: r.name, entry: d.entry, exit: d.exit,
                sides: String(d.sides ?? "BOTH") },
    }));
  }

  async function pick(ctid: string | number) {
    setPickErr(null);
    const r = await api("ctrader/select", { method: "POST", body: { ctid } });
    if (!r.ok) return setPickErr(r);
    invalidate("ctrader/status", "accounts", "me", "automation");
    await accounts.reload();
  }

  // With live closed there is nothing to choose: take the demo account as soon
  // as the account step is reached, so Continue is not waiting on a click that
  // has only one possible answer. MT5-active reaches the same state from
  // `mt5Status` alone — it never needs cTrader's `status` to have loaded.
  useEffect(() => {
    if (step >= 3 && !liveOffered && c.account !== "demo" && (status || mt5Active)) chooseAccount("demo");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, liveOffered, c.account, status, mt5Active]);

  function chooseAccount(intent: "demo" | "live") {
    set("account", intent);
    // MT5 is bound by `broker_kind` server-side (automation_setup._bind), not
    // by a cTrader account selection — there is no cTrader "pick" call to
    // make here, and making one would overwrite the account the rule should
    // actually run against with whatever cTrader account happens to be on
    // file, often just the default demo, unrelated to the MT5 login this
    // rule is really bound to.
    if (mt5Active) return;
    if (intent !== "demo" || !status) return;
    const demo = status.accounts.find((a) => a.mode === "demo");
    if (demo && String(status.selected?.ctid) !== String(demo.ctid)) void pick(demo.ctid);
  }

  function toggleAlso(id: string) {
    setC((x) => ({
      ...x,
      also: x.also.includes(id) ? x.also.filter((s) => s !== id) : [...x.also, id],
    }));
  }

  async function go(): Promise<string> {
    setErr(null); setNote("");
    let body;
    try { body = setupPayload(c, { stopSource: stopsEdited ? "client" : "default" }); } catch { return "The setup is incomplete."; }
    const res = await api<SetupResult>("automation/setup", { method: "POST", body });
    if (!res.ok) { setErr(res); return "Not started."; }
    invalidate("rules", "me", "automation");
    if (!res.data.executed) {
      const live = res.data.live;
      setNote(live?.summary || live?.label || "Live was not started.");
      return live?.label || "Live was not started.";
    }
    fireStartConfetti();
    return res.data.account === "live" ? "Started on live." : "Started on demo.";
  }

  const summary = [
    c.symbol || null,
    c.strategy?.label ?? (c.custom ? `${c.custom.name} (my method)` : null),
    c.timeframe,
    c.riskPercent ? `${pct(c.riskPercent)} per trade` : null,
    levelLabel,
    c.account === "live" ? "Live" : c.account === "demo" ? "Demo" : null,
  ].filter(Boolean).join(" · ");

  const startControl = !mt5.result ? <Spinner label="Checking active platform" />
    : !mt5.result.ok ? <ErrorNotice error={mt5.result} onRetry={mt5.reload} /> : (
    <>
      {action.kind === "demo" || action.kind === "live" ? (
          <ConfirmAction
            label={action.label}
            question={action.kind === "live"
              ? `Start on LIVE account #${action.accountId}? Real money moves.`
              : mt5Active ? `Start on MT5 demo${mt5Status.login ? " #" + mt5Status.login : ""}?`
              : `Start on demo account #${action.accountId}?`}
            onConfirm={go}
            busyLabel="Starting…"
            disabled={!!watchWarning || !!stepBlock(2, c) || !!running || !c.symbol || !!tfWarning}
            disabledReason={running
              ? "Automation is already running. Stop it from the dashboard before starting another."
              : watchWarning ?? tfWarning ?? stepBlock(2, c) ?? undefined}
            danger={action.kind === "live"}
          />
        ) : action.kind === "live_closed" ? (
          <Link className="btn" href={action.href}>{action.label}</Link>
        ) : (
          <Link className="btn" href="/connect">{action.label}</Link>
        )}
    </>
  );

  return (
    <main className="trade">
      <div className="page-head">
        <div>
          <h1>Automation setup</h1>
          <span className="sub">
            Choose the symbols, a strategy, the risk, and the account.
            Nothing trades until you review it and press Start.
          </span>
        </div>
      </div>

      <div className="chips" role="tablist" aria-label="Setup steps">
        {STEPS.map((label, i) => (
          <button key={label} type="button" role="tab" className="chip"
                  aria-selected={step === i} disabled={i > step}
                  onClick={() => setStep(i)}>
            {i + 1} {label}
          </button>
        ))}
      </div>

      {step === 0 ? (
        <section className="card" aria-labelledby="t-market">
          <div className="card-head"><h2 id="t-market"><span className="step-no">1</span> Symbols</h2></div>
          {mt5Active ? (
            <p className="trade-note">Add instruments to MT5 Market Watch. One ApexBridge EA on any chart
              covers the list. <button type="button" className="btn btn-ghost btn-sm"
                onClick={broker.reload}>Refresh instruments</button></p>
          ) : null}
          <div className="field"><span>Instrument to trade</span>
            <input type="search" placeholder="Search your broker's instruments, e.g. EURUSD, XAU, US30"
                   aria-label="Search instruments" value={query}
                   onChange={(e) => setQuery(e.target.value)} />
          </div>
          {view.classes.length > 1 ? (
            // Wrapping chips, not the equal-width segmented control: the class
            // labels differ in length ("Other · 412" against "All"), and seven
            // of them in equal columns printed over each other on a phone.
            <div className="chips" role="radiogroup" aria-label="Instrument class">
              {[{ id: "all", label: "All" },
                ...view.classes.map((k) => ({ id: k.id, label: `${k.label} · ${k.count}` }))]
                .map((o) => (
                  <button key={o.id} type="button" role="radio" className="chip"
                          aria-checked={symClass === o.id}
                          onClick={() => setSymClass(o.id)}>{o.label}</button>
                ))}
            </div>
          ) : null}
          {!broker.result ? <Spinner label="Reading your broker's instruments" /> : null}
          <div className="chips chips-symbols" role="radiogroup" aria-label="Instrument">
            {view.rows.map((r) => (
              <button key={r.id} type="button" role="radio" className="chip"
                      aria-checked={c.symbol === r.id}
                      aria-disabled={!r.tradeable} disabled={!r.tradeable}
                      title={r.reason ?? undefined}
                      onClick={() => set("symbol", r.id)}><InstrumentArt symbol={r.id} cls={r.class} />{r.id}</button>
            ))}
          </div>
          {view.rows.length === 0 && broker.result ? (
            <p className="muted trade-note">{mt5Active && !watch ? "Waiting for a Market Watch snapshot from the EA."
              : "No instrument matches. Clear the search or the class."}</p>
          ) : null}
          {view.matches > ROW_LIMIT ? (
            <p className="muted trade-note">Showing {ROW_LIMIT} of {view.matches}. Search to narrow it down.</p>
          ) : null}
          {view.source === "broker" && view.unsupported > 0 ? (
            <label className="field-inline" style={{ marginTop: ".4rem" }}>
              <input type="checkbox" checked={showAll}
                     onChange={(e) => setShowAll(e.target.checked)} />
              <span>Also list the {view.unsupported} the platform cannot trade yet</span>
            </label>
          ) : null}
          {shownReasons.length ? (
            <ul className="trade-note muted" style={{ paddingLeft: "1.1rem" }}>
              {shownReasons.map((t) => <li key={t}>{t}</li>)}
            </ul>
          ) : null}
          <p className="muted trade-note">
            {mt5Active ? (watch ? `MT5 Market Watch lists ${watch.length} instruments.` : null)
              : view.source === "broker"
              ? `Your broker lists ${view.total} instruments. ${view.total - view.unsupported} can be traded now; the rest are shown with the reason, not hidden.`
              : "Your broker's list could not be read, so this shows what the platform supports: forex with a USD leg, plus gold and silver."}
          </p>
          {c.symbol ? <InstrumentCard symbol={c.symbol} cls={view.rows.find((r) => r.id === c.symbol)?.class} /> : null}
          {c.symbol ? (
            <div className="field">
              <span>Also record <span className="hint">not traded in this release</span></span>
              <div className="chips chips-symbols" role="group" aria-label="Additional symbols">
                {view.rows.filter((r) => r.tradeable && r.id !== c.symbol).map((r) => (
                  <button key={r.id} type="button" className="chip"
                          aria-pressed={c.also.includes(r.id)}
                          onClick={() => toggleAlso(r.id)}><InstrumentArt symbol={r.id} cls={r.class} />{r.id}</button>
                ))}
              </div>
              <span className="field-note">
                {catalogue?.tradedSymbolNote
                  ?? "This release trades the first symbol. Any others are recorded and are not watched."}
              </span>
            </div>
          ) : null}
          <div className="field"><span>Timeframe</span>
            <SegmentedControl
              label="Timeframe"
              value={c.timeframe}
              onChange={(v) => set("timeframe", v)}
              options={TIMEFRAME_CHOICES.map((t) => ({ value: t, label: t }))}
            />
          </div>
          {tfWarning ? <div className="notice notice-warn" role="status">{tfWarning}</div> : null}
        </section>
      ) : null}

      {step === 1 ? (
        <StrategyStep
          lib={{ result: lib.result, reload: lib.reload }}
          strategies={strategies} groups={groups} shown={shown}
          family={family} setFamily={setFamily} tab={tab} setTab={setTab}
          myRules={{ result: myRules.result, reload: myRules.reload }}
          myMethods={myMethods} methodErr={methodErr} open={open} setOpen={setOpen}
          choice={c}
          onPick={(s) => setC((x) => ({ ...x, strategy: s, custom: null }))}
          onMethod={(r) => void pickMethod(r)}
        />
      ) : null}

      {step === 2 ? (
        <section className="card" aria-labelledby="t-risk">
          <div className="card-head"><h2 id="t-risk"><span className="step-no">3</span> Risk</h2></div>
          <div className="grid grid-2">
            <label className="field">
              <span>Capital allocated <span className="hint">account currency</span></span>
              <input type="number" min="1" step="100" aria-label="Capital allocated"
                     value={c.capitalAllocated}
                     onChange={(e) => set("capitalAllocated", e.target.value)} />
              <span className="field-note">
                The most this automation may size from. The server enforces it.
              </span>
            </label>
            <label className="field">
              <span>Max open positions</span>
              <input type="number" min="1" max="8" step="1" aria-label="Max open positions"
                     value={c.maxOpenPositions}
                     onChange={(e) => set("maxOpenPositions", e.target.value)} />
              <span className="field-note">A demo account holds one position at a time in this release.</span>
            </label>
          </div>
          <div className="field"><span>Risk per trade <span className="hint">% of the capital allocated</span></span>
            <div className="chips">
              <SegmentedControl
                label="Risk per trade"
                value={c.riskPercent}
                onChange={(v) => set("riskPercent", v)}
                options={RISK_PICKS.map((r) => ({ value: r, label: `${r}%` }))}
              />
              <input type="number" step="0.05" min="0.05" max="100" aria-label="Custom risk per trade, percent"
                     className="chip-input" value={c.riskPercent}
                     onChange={(e) => set("riskPercent", e.target.value)} />
            </div>
            {overLiveCap ? (
              <span className="field-note">
                A live account is capped at {LIVE_RISK_CAP}% per trade. This can start on demo, not on live.
              </span>
            ) : null}
          </div>
          <div className="grid grid-2">
            <label className="field"><span>Stop the day at <span className="hint">% down</span></span>
              <input type="number" step="0.5" min="0.5" max={DAILY_LOSS_CEILING}
                     aria-label="Stop the day at"
                     value={c.dailyLossPercent}
                     onChange={(e) => set("dailyLossPercent", e.target.value)} />
              <span className="field-note">
                No new entries once the day is this far down. The platform ceiling is {DAILY_LOSS_CEILING}%.
              </span>
            </label>
            <label className="field"><span>Stop loss <span className="hint">pips</span></span>
              <input type="number" min="1" max="500" step="1" aria-label="Stop loss pips"
                     value={c.stopLossPips}
                     onChange={(e) => { editedRef.current = true; setStopsEdited(true);
                                        set("stopLossPips", e.target.value); }} />
            </label>
            <label className="field"><span>Take profit <span className="hint">pips</span></span>
              <input type="number" min="1" max="2000" step="1" aria-label="Take profit pips"
                     value={c.takeProfitPips}
                     onChange={(e) => { editedRef.current = true; setStopsEdited(true);
                                        set("takeProfitPips", e.target.value); }} />
              <span className="field-note">These pip values are used exactly for the stop and target.</span>
            </label>
          </div>
          {defaults && c.stopLossPips === defStop && c.takeProfitPips === defTarget ? (
            <div className="field-note" role="status">{defaults.text}</div>
          ) : null}
          {stopWarn ? (
            <div className="notice notice-warn" role="status">
              {stopWarn.text}{" "}
              <button type="button" className="btn btn-quiet"
                      onClick={() => setStops(String(stopWarn.suggestPips),
                                              String(stopWarn.suggestPips * 2))}>
                Use {stopWarn.suggestPips} pips stop, {stopWarn.suggestPips * 2} target
              </button>
            </div>
          ) : null}
          {lotNotice ? (
            <div className={lotNotice.tone === "warn" ? "notice notice-warn" : "field-note"}
                 role="status">{lotNotice.text}</div>
          ) : null}
          <p className="trade-est" aria-live="polite">
            Most one trade is sized to lose: <strong><CurrencyTicker value={amounts.perTrade} /></strong>
            {" · "}Day stops at: <strong><CurrencyTicker value={amounts.perDay} /></strong>
            <span className="muted"> (limits from the capital you allocated, not a forecast)</span>
          </p>
          <div className="field"><span>Who acts on a setup</span>
            <div className="level-grid" role="radiogroup" aria-label="Who acts on a setup">
              {AUTOMATION_LEVELS.map((l) => (
                <button key={l.id} type="button" role="radio" className="level"
                        aria-checked={c.level === l.id} onClick={() => set("level", l.id)}>
                  <strong>{l.label}</strong>
                  <span>{l.does} {l.doesNot}</span>
                </button>
              ))}
            </div>
            {!c.level ? <span className="field-note">Choose one. It is never picked for you.</span> : null}
          </div>
        </section>
      ) : null}

      {step === 3 ? (
        <section className="card" aria-labelledby="t-account">
          <div className="card-head"><h2 id="t-account"><span className="step-no">4</span> Account</h2></div>
          {!mt5.result ? <Spinner label="Checking active platform" />
            : !mt5.result.ok ? <ErrorNotice error={mt5.result} onRetry={mt5.reload} />
            : mt5Active ? (
            <>
              {mt5Status ? (
                <p className="trade-note" role="status">
                  MT5 is your active broker. This runs on the account your EA
                  bridge is attached to{mt5Status.mode ? ` (${mt5Status.mode === "live" ? "LIVE" : mt5Status.mode.toUpperCase()})` : ""}.
                  {!mt5Status.connected
                    ? " The EA bridge has not synced recently — make sure MetaTrader is running with Algo Trading enabled."
                    : ""}
                  {" "}<Link href="/connect/mt5">Manage the MT5 connection</Link>.
                </p>
              ) : null}
            </>
          ) : (
            <>
          {accounts.result && !accounts.result.ok ? <ErrorNotice error={accounts.result} onRetry={accounts.reload} /> : null}
          {!accounts.result ? <Spinner label="Reading your accounts" /> : null}
          {status && !status.connected ? (
            <p>No broker connected yet. <Link href="/connect">Connect cTrader</Link> to run a strategy on an account.</p>
          ) : null}
          {liveOffered ? (
            <div className="chips" role="radiogroup" aria-label="Account">
              <button type="button" role="radio" className="chip" data-mode="demo"
                      aria-checked={c.account === "demo"}
                      onClick={() => chooseAccount("demo")}>Demo</button>
              <button type="button" role="radio" className="chip" data-mode="live"
                      aria-checked={c.account === "live"}
                      onClick={() => chooseAccount("live")}>Live</button>
            </div>
          ) : (
            // Live trading is not open on this platform, so asking "demo or
            // live?" is a question with one answer. It says so, and demo is
            // already chosen.
            <p className="trade-note" role="status">
              This runs on your demo account. Live trading is not open yet, so
              no live order can be sent.
            </p>
          )}
          {status?.connected ? (
            <p className="muted trade-note">
              Connected: {status.accounts.map((a) => `#${a.ctid} ${a.mode === "live" ? "LIVE" : "demo"}`).join(", ") || "none"}.
            </p>
          ) : null}
          {pickErr ? <ErrorNotice error={pickErr} /> : null}
          {c.account === "live" && action.kind === "live_closed" ? (
            <div className="notice notice-warn" role="status">
              <strong>{action.label}.</strong> {action.reason}{" "}
              <Link href={action.href}>Open live access</Link>
            </div>
          ) : null}
          {c.account === "live" && action.kind === "live" ? (
            <p className="muted trade-note">
              The server has cleared live for account #{action.accountId}. A start still goes through the order gate.
            </p>
          ) : null}
          {c.account === "demo" && action.kind === "demo" ? (
            <p className="muted trade-note">{mt5Active ? "MT5 demo account" : `cTrader · Demo account #${action.accountId}`}. No live order is sent.</p>
          ) : null}
            </>
          )}
        </section>
      ) : null}

      {step === 4 ? (
        <section className="card" aria-labelledby="t-review">
          <div className="card-head"><h2 id="t-review"><span className="step-no">5</span> Review</h2></div>
          <SetupSummary choice={c}
            accountId={action.kind === "demo" || action.kind === "live" ? action.accountId : null} />

          <dl className="trade-note">
            <div><dt>Symbols</dt><dd>{[c.symbol, ...c.also].filter(Boolean).join(", ") || "—"}</dd></div>
            <div><dt>Timeframe</dt><dd>{c.timeframe}</dd></div>
            <div><dt>Strategy</dt><dd>{c.strategy?.label ?? c.custom?.name ?? "—"}</dd></div>
            <div><dt>Capital allocated</dt><dd>{c.capitalAllocated || "—"}</dd></div>
            <div><dt>Risk per trade</dt><dd>{pct(c.riskPercent) || "—"}</dd></div>
            <div><dt>Max daily loss</dt><dd>{pct(c.dailyLossPercent) || "—"}</dd></div>
            <div><dt>Max open positions</dt><dd>{c.maxOpenPositions || "—"}</dd></div>
            <div><dt>Stop / target</dt><dd>{c.stopLossPips} / {c.takeProfitPips} pips</dd></div>
            <div><dt>Who acts</dt><dd>{levelLabel || "—"}</dd></div>
            <div><dt>Account</dt><dd>{c.account === "live" ? "Live" : c.account === "demo" ? "Demo" : "—"}</dd></div>
          </dl>
          <p className="muted trade-note">
            {catalogue?.tradedSymbolNote}
            {" "}{catalogue?.disclaimer
              ?? "Past performance does not guarantee future results."}
          </p>
          {lotNotice ? <div className="notice notice-warn" role="status">{lotNotice.text}</div> : null}
          {riskPreviewPanel ? (
            <div className={riskPreviewPanel.warn ? "notice notice-warn" : "notice"}
                 role="status" data-testid="risk-preview">
              <ul className="plain-list">
                {riskPreviewPanel.lines.map((line) => <li key={line}>{line}</li>)}
              </ul>
              <p className="muted" style={{ fontSize: ".78rem" }}>{riskPreviewPanel.note}</p>
            </div>
          ) : riskPreview.result && !riskPreview.result.ok ? (
            <p className="muted trade-note">Could not read the risk preview right now.</p>
          ) : null}
          {tfWarning ? <div className="notice notice-warn" role="status">{tfWarning}</div> : null}
          <SetupBacktest setup={{
            symbols: [c.symbol], timeframe: c.timeframe,
            ...(c.strategy ? { strategy: c.strategy.id } : { sourceRuleId: c.custom?.ruleDocId }),
            stopLossPips: Number(c.stopLossPips), takeProfitPips: Number(c.takeProfitPips),
          }} />
          {c.account === "live" && action.kind === "live_closed" ? (
            <div className="notice notice-warn" role="status">
              <strong>{action.label}.</strong> {action.reason}{" "}
              <Link href={action.href}>{action.label}</Link>
            </div>
          ) : null}
        </section>
      ) : null}

      {err ? <ErrorNotice error={err} /> : null}
      {note ? <div className="notice notice-warn" role="status">{note}</div> : null}

      <div className="trade-bar" role="region" aria-label="Setup" data-step={step}>
        <div className="trade-bar-sum">
          <span className="label-xs">Step {step + 1} of {STEPS.length}</span>
          <span>{summary || "Nothing chosen yet"}</span>
        </div>
        <span className="btn-row">
          {step > 0 ? (
            <button type="button" className="btn btn-ghost" onClick={() => setStep((n) => n - 1)}>Back</button>
          ) : null}
          {step < 4 ? (
            <button type="button" className="btn" disabled={!!block}
                    onClick={() => setStep((n) => n + 1)}>Continue</button>
          ) : startControl}
        </span>
        {step < 4 && block ? <span className="muted" style={{ fontSize: ".8rem" }}>{block}</span> : null}
      </div>
    </main>
  );
}

/** The symbols read, named here so the page does not import the type twice. */
type SymbolsReadish = Parameters<typeof symbolView>[0];
