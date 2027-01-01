"use client";
/**
 * The dashboard answers five questions, in this order:
 *
 *   1. What account am I using?
 *   2. Is automation running?
 *   3. What rule is active?
 *   4. What did the system decide?
 *   5. Was an order placed?
 *
 * Everything else is one click away. The previous version led with four
 * counters and the word STOPPED, which is accurate and answers none of them.
 *
 * No state on this page is optimistic. A control that changes whether money
 * can move goes through ConfirmAction and shows the API's own answer, and a
 * read that failed shows why it failed rather than an empty list.
 */
import { useState } from "react";
import Link from "next/link";
import { Activity, ChevronRight, FileText, Plug, RefreshCw, Shield } from "lucide-react";
import { api, type ApiError } from "@/lib/api";
import { invalidate, invalidateBrokerViews, useRead, whenSynced } from "@/lib/use-api";
import { ConfirmAction, StopDialog } from "@/components/app/shell";
import {
  AccountLimitNotice, ErrorNotice, ExecutionBadge, PlanNotice, Spinner,
  TrialNotice,
} from "@/components/app/state";
import { PendingApproval } from "@/components/app/pending-approval";
import { liveCleared as gateCleared, liveNotice } from "@/components/app/live-access";
import { DataTable, Num, Side, When } from "@/components/app/table";
import { WhyCard } from "@/components/app/why-card";
import { EmergencyStop } from "@/components/app/emergency-stop";
import { DashboardCustomise } from "@/components/app/dashboard-customise";
import { useHiddenWidgets, type WidgetId } from "@/lib/dashboard-layout";
import { runAutomationControl, type ControlAction, type ControlResult } from "@/components/app/automation-control";
import { collapseRepeated, plainAutomation, plainDecision, plainLicence, plainRead, toneClass, tonePill } from "@/components/app/plain";
import { OverviewBand, type Tile } from "@/components/app/overview-band";
import { FirstRunChecklist } from "@/components/app/first-run";
import { JourneyStrip } from "@/components/app/journey-strip";
import { AccountsDuo, type AccountFigure } from "@/components/app/accounts-duo";
import { WelcomeColour } from "@/components/app/welcome-colour";
import { PipelineFlow } from "@/components/app/pipeline-flow";
import { LivingBackdrop } from "@/components/app/living-backdrop";
import { MarketPanel } from "@/components/chart/market-panel";
import type {
  AutomationState, CtraderStatus, JournalPage, Me, Mt5Status, OrdersRead,
  Position, PositionsRead, RuleSummary,
} from "@/lib/api";

/** A read that failed, said plainly, with the action that fixes it. */
function Unavailable({ status, reason, compact = false, mt5 = false }: {
  status: string; reason?: string; compact?: boolean; mt5?: boolean;
}) {
  if (mt5 && (status === "not_connected" || status === "reauth_required")) {
    return <Link href="/connect/mt5">Check the MT5 connection</Link>;
  }
  const p = plainRead(status, reason);
  if (!p) return null;
  if (compact && status === "not_connected") {
    return <p className="empty">Choose an account to view this data.</p>;
  }
  return (
    <div className={p.tone === "short" ? "notice notice-warn" : "notice"} role="status">
      <p style={{ fontWeight: 600 }}>{p.label}</p>
      {p.detail ? <p className="muted" style={{ fontSize: ".82rem" }}>{p.detail}</p> : null}
      {/* QUIET, because this panel is not the one asking.
          Every panel reports its own read, which is the point — an empty
          table must never stand in for "we could not look". But on a first
          visit all four of them are not-connected at once, and when each
          carried a filled button the screen showed four identical shouting
          calls to action with no way to tell which one to press. The
          Automation panel keeps the filled one; these offer the same fix
          without competing with it. */}
      {status === "not_connected" ? (
        <Link className="btn btn-ghost btn-sm" href="/connect">Connect cTrader</Link>
      ) : status === "reauth_required" ? (
        <Link className="btn btn-ghost btn-sm" href="/connect">Reconnect cTrader</Link>
      ) : null}
    </div>
  );
}

export default function Dashboard() {
  const hidden = useHiddenWidgets();
  const show = (id: WidgetId) => !hidden.has(id);
  const me = useRead<Me>("me", 120_000);
  const ct = useRead<CtraderStatus>("ctrader/status", 60_000);
  const mt5 = useRead<Mt5Status>("mt5/status", 60_000);
  const auto = useRead<AutomationState>("automation", 30_000);
  const pos = useRead<PositionsRead>("positions", 45_000);
  const ord = useRead<OrdersRead>("orders", 60_000);
  const jr = useRead<JournalPage>("journal?limit=8", 45_000);
  const rules = useRead<{ rules: RuleSummary[] }>("rules", 120_000);
  const reads = useRead<{ accounts: AccountFigure[] }>("accounts/reads", 45_000);
  const [busy, setBusy] = useState(false);
  // A refusal from the account picker. Its own state rather than a shared
  // one: it must survive the status reload that follows, which is the
  // moment the old code lost it.
  const [selectErr, setSelectErr] = useState<ApiError | null>(null);
  // What the last Start / Pause / Resume / Stop did, kept HERE and not inside
  // the button that was pressed: on a successful Stop that button unmounts, and
  // the sentence saying open positions were NOT closed went with it.
  const [controlResult, setControlResult] = useState<ControlResult | null>(null);

  const account = mt5.result?.ok && ct.result?.ok ? ct.result.data : null;
  const mt5Status = mt5.result?.ok ? mt5.result.data : null;
  // MT5 being this user's active broker is a fact the EA bridge reports, not
  // a guess from the cTrader link — a client who switched to MT5 can still
  // have a stale cTrader connection on file, and this dashboard must follow
  // the broker automation actually trades through, not whichever one has an
  // account number to show.
  const mt5Active = mt5Status?.isCurrentBroker === true;
  const selected = mt5Active ? null : account?.selected ?? null;
  const activeMode = mt5Active
    ? (mt5Status.mode === "demo" || mt5Status.mode === "live" ? mt5Status.mode : null)
    : selected?.mode ?? null;
  const running = auto.result?.ok ? auto.result.data : null;
  const licence = me.result?.ok ? me.result.data.licence.state : undefined;
  // The server's verdict, used as given. See ExecutionBadge for why this is
  // not recombined from `licence` and `selected.mode` here.
  const execution = me.result?.ok ? me.result.data.execution : null;
  const allRules = rules.result?.ok ? rules.result.data.rules : [];
  const activeRule = allRules.find((r) => r.ruleDocId === running?.ruleDocId)
    ?? allRules.find((r) => r.state === "active")
    ?? null;

  // `mt5` is in this list too: when MT5 is the active broker, its own read
  // is the one that's actually refreshing, and the header must not show
  // "Last synced never" just because the (stale, inactive) cTrader read
  // hasn't ticked.
  const lastSync = Math.max(...[ct, mt5, auto, pos, jr].map((r) => r.lastSync ?? 0)) || null;
  const loopSplit = running?.desiredState === "running" && running.loopActive === false;
  const autoPlain = loopSplit
    ? {
        label: "Loop not active",
        detail: "Automation is marked running. The loop is not active on this server.",
        tone: "neutral" as const,
      }
    : plainAutomation(running?.state, !!activeRule, {
        closed: running?.marketClosed, message: running?.marketMessage,
      });
  const licPlain = plainLicence(licence);
  // MT5 has no live-activation path on this deployment (mt5_link.activate
  // only ever verifies DEMO), so an MT5-active user is always treated as the
  // demo case here — there is no separate "selected account" to be demo or
  // live, only the one login the EA bridge activated.
  const isDemo = activeMode === "demo";
  // A live account the SERVER has cleared, and cleared for live specifically.
  // Both halves matter: `canAutomate` alone could be a verdict about the demo
  // account the client just switched away from, because the picker and `me`
  // refresh on different clocks.
  const liveCleared = !mt5Active && gateCleared(execution);
  const demoAccount = account?.accounts.find((a) => a.mode === "demo") ?? null;
  const startDemoWhileLiveClosed = !mt5Active && Boolean(demoAccount) && !isDemo && !liveCleared;
  const liveCopy = liveNotice(execution);
  const runningThis = running?.state === "running" || running?.state === "paused";

  // The first-glance tiles. Each is derived from a read the page makes anyway,
  // and each is null until that read answers — see OverviewBand.
  const openPositions = pos.result?.ok && pos.result.data.status === "ok"
    ? (pos.result.data.positions ?? []).length : null;
  const overview: Tile[] = [
    {
      label: "Broker",
      value: mt5Active
        ? (mt5Status?.connected ? "MT5" : "MT5 (EA offline)")
        : selected ? `cTrader #${selected.ctid}` : account && !account.connected ? "Not connected" : account ? "None chosen" : null,
      note: mt5Active
        ? (activeMode === "live" ? "Live account" : activeMode === "demo" ? "Demo account" : null)
        : selected ? (selected.mode === "demo" ? "Demo account" : "Live account") : null,
    },
    {
      label: "State",
      value: !running ? null : loopSplit
        ? "Loop not active"
        : (running.state === "running" && running.marketClosed
          ? "Market closed"
          : { running: "Running", paused: "Paused", stopped: "Stopped", blocked: "Blocked" }[running.state]),
      note: loopSplit
        ? "Marked running. The loop is not active on this server."
        : running?.state === "running" && running.marketClosed
          ? (running.marketMessage ?? "The loop is idle until the market reopens.")
          : running?.blockReason
            ?? (running && running.state !== "stopped" && running.state !== "blocked" ? running.levelLabel ?? null : null),
      tone: running?.state === "running" && !running.marketClosed && !loopSplit ? "long" : "neutral",
    },
    {
      label: "Rule",
      value: activeRule ? (activeRule.name || "(untitled)") : rules.result?.ok ? "None active" : null,
      note: activeRule ? `${activeRule.timeframe} · v${activeRule.version}` : null,
    },
    {
      label: "Positions",
      value: openPositions === null ? null : String(openPositions),
      note: openPositions === null ? null : "open at your broker",
    },
  ];

  /**
   * Choosing which connected account to use.
   *
   * The result used to be thrown away: `await api(...)` with nothing read
   * from it, then a reload. So a refusal produced NOTHING — the dropdown
   * snapped back, the strip still said "No account selected", and the
   * reader was given no reason and no retry. The owner hit it on a phone
   * on 2026-10-04, where the server was answering
   * `429 RATE_LIMITED retryAfterSec=42` because select shared a bucket with
   * the OAuth round he had just spent. The rate limit is fixed; this is the
   * reason he could not see it, and it would have hidden the next failure
   * just as well.
   *
   * `me` is invalidated with the status because `execution` is derived from
   * which account is selected — canAutomate and the DEMO badge both move.
   */
  async function select(ctid: number | string) {
    setBusy(true);
    setSelectErr(null);
    const r = await api("ctrader/select", { method: "POST", body: { ctid } });
    setBusy(false);
    if (!r.ok) setSelectErr(r);
    invalidateBrokerViews();
  }

  async function control(action: ControlAction, closePositions?: boolean) {
    setControlResult(null);
    const res = await runAutomationControl(action, {
      ruleDocId: activeRule?.ruleDocId, closePositions, reload: auto.reload,
    });
    setControlResult(res);
    // The text lives in the panel below, which outlives the button.
    return "";
  }

  return (
    <main className="dash">
      <div className="dash-orb" aria-hidden="true" />
      <div className="dash-aurora" aria-hidden="true"><i /><i /><i /><LivingBackdrop /></div>
      <WelcomeColour />
      <div className="page-head">
        <div>
          <h1>Dashboard</h1>
          <span className="sub">Your account, rule and current automation state in one place. Last synced {whenSynced(lastSync)}</span>
        </div>
        <span className="btn-row">
        <DashboardCustomise hidden={hidden} />
        <button className="btn btn-ghost btn-sm" onClick={() => {
          void ct.reload(); void auto.reload(); void pos.reload(); void ord.reload();
          void jr.reload(); void rules.reload(); void me.reload(); void reads.reload();
          invalidate("automation/why");
        }}>
          <RefreshCw className="ico" aria-hidden /> Refresh
        </button>
        </span>
      </div>

      <JourneyStrip
        auto={auto.result} rules={rules.result} mode={activeMode}
        liveOpen={liveCleared}
        hasDemo={activeMode === "demo" || Boolean(account?.accounts.some((a) => a.mode === "demo"))}
      />

      <PipelineFlow
        account={mt5Active ? `MT5${mt5Status.login ? " #" + mt5Status.login : ""}`
          : selected ? `cTrader #${selected.ctid} · ${selected.mode === "demo" ? "Demo" : "Live"}` : null}
        accountReady={mt5Active ? mt5Status.connected : !!selected}
        rule={activeRule ? (activeRule.name || "(untitled)") : null}
        ruleReady={!!activeRule}
        running={running?.state === "running" && !running.marketClosed}
        decisions={jr.result?.ok && jr.result.data.status === "ok" ? jr.result.data.entries.length : null}
      />

      <AccountsDuo
        accounts={account?.accounts ?? null} selected={selected}
        execution={execution} running={running}
        figures={reads.result?.ok ? reads.result.data.accounts : null}
        figuresLoading={reads.loading && !reads.result}
        mt5={mt5Status}
      />
      {reads.result && !reads.result.ok ? (
        <ErrorNotice error={reads.result} onRetry={reads.reload} />
      ) : null}

      {mt5Status ? <FirstRunChecklist
        me={me.result} ct={ct.result} mt5={mt5Status} auto={auto.result} rules={rules.result}
      /> : null}

      <OverviewBand tiles={overview} />

      <div className="workspace">
        <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>

          {/* ── 0: the one thing on this screen with a deadline ──────────
              A setup the rule proposed at the Approval Required level opens
              only if the client agrees, and it expires five minutes after it
              was found. So it leads — above the account, above the running
              state — and it renders nothing at all when none is waiting,
              which is most of the time.

              It reads `approvals` itself rather than taking a prop. Nothing
              else on this page needs that read, and a pending proposal has
              to be answerable from wherever it is shown. */}
          <PendingApproval />

          {/* ── 1 + 2: which account, and is it running ─────────────── */}
          <section className="card">
            <div className="card-head">
              <h2>Automation</h2>
              <span className="btn-row">
                <ExecutionBadge execution={execution} />
                {licence === "revoked" ? (
                  <Link className={tonePill(licPlain.tone)} href="/license">
                    Licence: {licPlain.label}
                  </Link>
                ) : null}
              </span>
            </div>

            {!mt5Active && ct.result && !ct.result.ok ? <ErrorNotice error={ct.result} onRetry={ct.reload} /> : null}

            {/* The trial clock, above the pricing sentence it belongs to.
                The server has always reported the days left; until this was
                here, nothing in the browser read them, so the free period
                ran out without the client ever seeing it count down. */}
            {running?.marketMessage ? (
              <p className="notice" role="status">{running.marketMessage}</p>
            ) : null}
            {mt5Active && mt5Status?.openBlockReason ? (
              <p className="notice notice-warn" role="alert">
                {mt5Status.openBlockReason} <Link href="/connect/mt5">Open the MT5 connection</Link>
              </p>
            ) : null}
            {running?.blockReason ? (
              <p className="notice notice-warn" role="status">{running.blockReason}</p>
            ) : null}

            <TrialNotice execution={execution} />

            {/* What this release costs and what it cannot do, in the
                server's words. It sits above the account picker because it
                is the answer to the question somebody has before they
                connect anything. */}
            <PlanNotice execution={execution} />

            {mt5.result && !mt5.result.ok ? <ErrorNotice error={mt5.result} onRetry={mt5.reload} />
              : !mt5Active && account === null ? <Spinner label="Checking your broker link" />
              : !mt5Active && !account!.connected ? (
                <div className="notice">
                  <p style={{ fontWeight: 600 }}>cTrader account not connected</p>
                  <p className="muted" style={{ fontSize: ".82rem" }}>
                    Orders are placed through an account you connect yourself.
                    Nothing runs until one is connected and selected.
                  </p>
                  <Link className="btn btn-sm" href="/connect">
                    <Plug className="ico" aria-hidden /> Connect cTrader
                  </Link>
                </div>
              ) : (
                <>
                  {/* MT5, when it's the active broker, replaces the cTrader
                      account picker entirely — there is no account to choose
                      here, the loop trades through whichever login the EA
                      bridge activated (apex/platform/mt5_link.activate). The
                      automation controls below (Start/Pause/Resume/Stop) are
                      broker-agnostic and still apply unchanged. */}
                  {mt5Active ? (
                    <div className="notice" role="status">
                      <p style={{ fontWeight: 600 }}>
                        MT5{mt5Status?.mode ? ` · ${mt5Status.mode === "live" ? "LIVE" : mt5Status.mode.toUpperCase()}` : ""}
                      </p>
                      <p className="muted" style={{ fontSize: ".82rem" }}>
                        {mt5Status?.connected
                          ? "Orders are placed through the EA bridge attached to your MetaTrader terminal."
                          : "The EA bridge has not synced recently — make sure MetaTrader is running with Algo Trading enabled."}
                      </p>
                      <Link className="btn btn-ghost btn-sm" href="/connect/mt5">Manage the MT5 connection</Link>
                    </div>
                  ) : (
                  <>
                  {account!.needsReconnect ? (
                    <div className="notice notice-warn" role="alert">
                      <p style={{ fontWeight: 600 }}>Reconnect cTrader</p>
                      <p className="muted">The broker rejected the saved authorisation. Reconnect before reading account data.</p>
                      <Link className="btn btn-sm" href="/connect">Reconnect cTrader</Link>
                    </div>
                  ) : null}
                  <label className="field">
                    <span>Account</span>
                    <select
                      value={selected ? String(selected.ctid) : ""}
                      disabled={busy}
                      onChange={(e) => { if (e.target.value) void select(e.target.value); }}
                    >
                      <option value="" disabled>Choose an account</option>
                      {account!.accounts.map((a) => (
                        <option
                          key={String(a.ctid)}
                          value={String(a.ctid)}
                          /* A live account is never selectable here. The
                             backend refuses it too; this only avoids
                             offering it. */
                          disabled={a.mode === "live" && !account!.liveAllowed}
                        >
                          #{a.ctid} — {a.mode === "live" ? "live (not available)" : "demo"}
                        </option>
                      ))}
                    </select>
                  </label>
                  </>
                  )}

                  {/* The server's own words. Silence here is what made the
                      account unselectable without saying so: the picker
                      snapped back, the strip still read "No account
                      selected", and nothing on screen said why. */}
                  {/* The account-limit refusal has somewhere to go, so it
                      renders as the notice that carries the link and its
                      disclosure rather than as a red line with no way
                      forward. Switching accounts is possible from here as
                      well as from the Accounts page, and a client who hit the
                      limit here would otherwise read a reason and be given
                      nothing to do about it. One shared component, so the
                      disclosure cannot drift between the two screens. */}
                  {selectErr?.code === "ACCOUNT_LIMIT" ? (
                    <AccountLimitNotice error={selectErr} />
                  ) : selectErr ? (
                    <ErrorNotice error={selectErr}
                                 onRetry={selected ? undefined : () => setSelectErr(null)} />
                  ) : null}

                  <div
                    className="verdict-banner"
                    data-kind={autoPlain.tone === "long" ? "buy" : undefined}
                    style={{ marginTop: "var(--sp-2)" }}
                  >
                    <Activity
                      className="ico" aria-hidden
                      style={{ width: 20, height: 20, flex: "none", color: "var(--a4t-link)" }}
                    />
                    <div className="vb-body" style={{ flex: 1 }}>
                      <p className={`verdict ${toneClass(autoPlain.tone)}`} style={{ fontSize: "1.15rem" }}>
                        {autoPlain.label}
                      </p>
                      {autoPlain.detail ? <p className="vb-note">{autoPlain.detail}</p> : null}
                    </div>
                  </div>

                  {!selected && !mt5Active ? (
                    <p className="muted" style={{ fontSize: ".82rem", marginTop: "var(--sp-2)" }}>
                      Choose an account above before starting.
                    </p>
                  ) : !mt5Active && !isDemo && !liveCleared && !demoAccount ? (
                    <div className="notice notice-warn" role="alert">
                      {/* WHY THIS IS NOT JUST `!isDemo` ANY MORE.
                          A hardcoded refusal was right while no deployment
                          could execute live. It stopped being right the day
                          one could: it would have shown a paying client, on
                          a deployment with the switch open, that live is
                          unavailable — and hidden the Start button from them
                          entirely. The browser would have been overruling a
                          server that said yes.
                          `liveCleared` requires the server's verdict to be
                          about THIS mode. The picker and `me` poll on
                          different clocks, so a verdict describing the demo
                          account must not unlock controls for a live one;
                          requiring accountMode === "live" is what rules that
                          out. The fallback sentence is unchanged and still
                          pinned to the Python source by content.test.ts. */}
                      {liveCopy.lead}
                      {liveCopy.details.length ? (
                        <ul>
                          {liveCopy.details.map((detail) => (
                            <li key={detail}>{detail}</li>
                          ))}
                        </ul>
                      ) : null}
                    </div>
                  ) : (
                    <>
                    {startDemoWhileLiveClosed ? (
                      <div className="notice notice-warn" role="status">
                        <p style={{ fontWeight: 600 }}>Live trading is not enabled</p>
                        <p className="muted">{liveCopy.lead} Demo automation stays available.</p>
                      </div>
                    ) : null}
                    <div className="btn-row" style={{ marginTop: "var(--sp-3)" }}>
                      {!runningThis ? (
                        <ConfirmAction
                          label={startDemoWhileLiveClosed ? "Start on demo" : "Start"}
                          question={startDemoWhileLiveClosed
                            ? `Start on demo account #${demoAccount?.ctid}? No live order is sent.`
                            : (activeRule ? `Start watching with "${activeRule.name || "this rule"}"?` : "Start?")}
                          disabled={!activeRule || (startDemoWhileLiveClosed ? licence === "revoked" : !execution?.canAutomate)}
                          disabledReason={
                            !activeRule ? "Activate a rule first"
                              : startDemoWhileLiveClosed ? undefined
                              : !execution?.canAutomate
                                ? execution?.message ?? "Access is being checked"
                                : undefined
                          }
                          onConfirm={async () => {
                            if (startDemoWhileLiveClosed && demoAccount
                                && String(selected?.ctid) !== String(demoAccount.ctid)) {
                              const picked = await api("ctrader/select", { method: "POST", body: { ctid: demoAccount.ctid } });
                              if (!picked.ok) {
                                setSelectErr(picked);
                                return picked.message || "Could not use the demo account.";
                              }
                              invalidateBrokerViews();
                            }
                            return control("start");
                          }}
                        />
                      ) : null}
                      {/* A PAUSE STOPS THE WHOLE LOOP, not just new entries.
                          While paused there is no trailing stop, no
                          break-even and no exit condition — an open position
                          keeps only what the broker already holds. */}
                      {running?.state === "running" ? (
                        <ConfirmAction label="Pause"
                                       question="Pause automation? Anything already open stops being managed too — it keeps only the stop-loss your broker holds."
                                       onConfirm={() => control("pause")} />
                      ) : null}
                      {running?.state === "paused" ? (
                        <ConfirmAction label="Resume" question="Resume automation?" onConfirm={() => control("resume")} />
                      ) : null}
                      {/* SAYS WHAT STOP DOES NOT DO, BEFORE IT IS PRESSED.
                          "Stop automation?" invited the reading that it also
                          closes what is open, which it does not — and finding
                          that out afterwards, from a sentence under a button,
                          is finding it out too late. */}
                      {runningThis ? (
                        <StopDialog onConfirm={(closePositions) => control("stop", closePositions)} />
                      ) : null}
                    </div>
                    </>
                  )}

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

                  {/* The client's own panic button. Offered on a selected DEMO
                      account only: closing is a demo capability in this
                      release, and a button that closes nothing on a live
                      selection would be a worse lie than no button. */}
                  <div id="stop" style={{ scrollMarginTop: "4.5rem" }}>
                    {isDemo ? (
                      // "mt5" is the server's own sentinel accountId for an
                      // MT5-sourced read (apex.platform.broker_read.MT5_ACCOUNT_ID)
                      // — the cTrader `selected.ctid` would be stale or simply
                      // wrong once MT5 is the active broker.
                      <EmergencyStop ctid={mt5Active ? "mt5" : selected?.ctid ?? null}
                                     reloadAutomation={auto.reload} />
                    ) : null}
                  </div>
                </>
              )}
          </section>

          {/* ── 3: the market the active rule is watching ───────────── */}
          {show("market") ? (
          <MarketPanel
            title="Market"
            ctid={mt5Active ? "mt5" : selected?.ctid ?? null}
            mode={activeMode}
            symbols={(activeRule?.symbols as string[] | undefined) ?? []}
            timeframe={activeRule?.timeframe}
          />
          ) : null}

          {show("why") ? (
          <WhyCard />
          ) : null}

          <section className="mobile-dashboard-cards" aria-label="Trading context">
            <Link className="mobile-context-card" href="/rules">
              <span className="mobile-context-icon mobile-context-violet"><Shield size={22} aria-hidden /></span>
              <span className="mobile-context-body">
                <span className="mobile-context-kicker">RISK GUARD</span>
                <strong>
                  {running?.state === "paused" ? "Trading paused"
                    : running?.state === "running" && running.marketClosed ? "Market closed"
                    : running?.state === "running" ? "Risk checks on" : "Automation is not running"}
                </strong>
                <span>Your risk limits are checked before every action. Open rules to change them.</span>
              </span>
              <ChevronRight size={19} aria-hidden />
            </Link>
            <Link className="mobile-context-card" href={activeRule ? `/rules/${activeRule.ruleDocId}` : "/rules/new"}>
              <span className="mobile-context-icon mobile-context-lilac"><FileText size={22} aria-hidden /></span>
              <span className="mobile-context-body">
                <span className="mobile-context-kicker">ACTIVE RULE</span>
                <strong>{activeRule?.name || "No active rule"}</strong>
                <span>{activeRule ? `${(activeRule.symbols ?? []).join(", ") || "No symbol"} · ${activeRule.timeframe}` : "Create a rule to see its status here."}</span>
              </span>
              <ChevronRight size={19} aria-hidden />
            </Link>
          </section>

          {/* ── 4 + 5: what did it decide, and was anything placed ──── */}
          {show("decisions") ? (
          <section className="card">
            <div className="card-head">
              <h2>What the rule decided</h2>
              <Link className="link-sm" href="/journal">Full journal →</Link>
            </div>
            <p className="muted" style={{ fontSize: ".8rem", marginBottom: "var(--sp-3)" }}>
              Every check is recorded, including the ones that decided to do
              nothing.
            </p>
            {jr.result && !jr.result.ok ? <ErrorNotice error={jr.result} onRetry={jr.reload} /> : null}
            {jr.result?.ok ? (
              jr.result.data.entries.length ? (
                <div className="records">
                  {collapseRepeated(jr.result.data.entries).map(({ row: e, count }) => {
                    const p = plainDecision(e);
                    return (
                      <article className={p.label === "Engine error" ? "record halo" : "record"} key={e.entryId}>
                        <div className="record-head">
                          <span className="record-title">
                            <span className={toneClass(p.tone)}>{p.label}</span>
                            {e.symbol ? <span className="muted"> · {e.symbol}</span> : null}
                            {count > 1 ? <span className="dim"> · repeated {count} times</span> : null}
                          </span>
                          <span className="dim" style={{ fontSize: ".74rem" }}><When ts={e.ts} /></span>
                        </div>
                        {p.detail ? (
                          <p className="muted" style={{ fontSize: ".82rem" }}>{p.detail}</p>
                        ) : null}
                      </article>
                    );
                  })}
                </div>
              ) : (
                <p className="empty">
                  Nothing recorded yet. Once automation is watching, every
                  check appears here.
                </p>
              )
            ) : jr.result ? null : <Spinner />}
          </section>
          ) : null}
        </div>

        {/* ── inspector ───────────────────────────────────────────────── */}
        <aside className="inspector">

          {/* 3: what rule is active */}
          {show("rule") ? (
          <section className="card">
            <div className="card-head">
              <h2>Active rule</h2>
              <Link className="link-sm" href="/rules">All rules →</Link>
            </div>
            {rules.result && !rules.result.ok ? <ErrorNotice error={rules.result} /> : null}
            {rules.result?.ok ? (
              activeRule ? (
                <>
                  <p style={{ fontWeight: 600 }}>
                    <Link href={`/rules/${activeRule.ruleDocId}`}>
                      {activeRule.name || "(untitled)"}
                    </Link>
                  </p>
                  <div className="btn-row" style={{ marginTop: "var(--sp-2)" }}>
                    <span className="pill pill-muted">{(activeRule.symbols ?? []).join(", ") || "no market"}</span>
                    <span className="pill pill-muted">{activeRule.timeframe}</span>
                    <span className="pill pill-muted mono">v{activeRule.version}</span>
                  </div>
                  <p className="dim" style={{ fontSize: ".78rem", marginTop: "var(--sp-2)" }}>
                    Open the rule to preview what it would decide right now.
                  </p>
                </>
              ) : (
                <div className="notice">
                  <p>No active rule.</p>
                  <Link className="btn btn-sm" href="/rules/new">Create a rule</Link>
                </div>
              )
            ) : <Spinner />}
          </section>
          ) : null}

          {/* 5: positions and orders, from the broker or not at all */}
          {show("positions") ? (
          <section className="card">
            <div className="card-head">
              <h2>Open positions</h2>
              <Link className="link-sm" href="/positions">All →</Link>
            </div>
            {pos.result && !pos.result.ok ? <ErrorNotice error={pos.result} onRetry={pos.reload} /> : null}
            {pos.result?.ok ? (
              pos.result.data.status === "ok" ? (
                <DataTable<Position>
                  rows={pos.result.data.positions ?? []}
                  rowKey={(p) => String(p.positionId)}
                  /* Only ever said after status ok, so it is a fact the
                     broker confirmed rather than a guess. */
                  empty="No open positions."
                  cardTitle={(p) => p.symbol}
                  cardBadge={(p) => <Side side={p.side} />}
                  columns={[
                    { key: "symbol", header: "Symbol", cell: (p) => p.symbol },
                    { key: "side", header: "Side", cell: (p) => <Side side={p.side} />, hideOnCard: true },
                    { key: "units", header: "Units", num: true, cell: (p) => <Num value={p.units} /> },
                    { key: "entry", header: "Entry", num: true, cell: (p) => <Num value={p.entryPrice} /> },
                  ]}
                />
              ) : (
                <Unavailable mt5={mt5Active} status={pos.result.data.status} reason={pos.result.data.reason}
                             compact={pos.result.data.status === "not_connected"} />
              )
            ) : <Spinner />}
          </section>
          ) : null}

          {show("orders") ? (
          <section className="card">
            <div className="card-head">
              <h2>Pending orders</h2>
              <Link className="link-sm" href="/orders">All →</Link>
            </div>
            {ord.result && !ord.result.ok ? <ErrorNotice error={ord.result} onRetry={ord.reload} /> : null}
            {ord.result?.ok ? (
              ord.result.data.status === "ok" ? (
                (ord.result.data.orders ?? []).length ? (
                  <p>{(ord.result.data.orders ?? []).length} waiting at the broker.</p>
                ) : <p className="empty">No pending orders.</p>
              ) : (
                <Unavailable mt5={mt5Active} status={ord.result.data.status} reason={ord.result.data.reason}
                             compact={ord.result.data.status === "not_connected"} />
              )
            ) : <Spinner />}
          </section>
          ) : null}

          <section className="card card-flat">
            <p className="muted" style={{ fontSize: ".8rem", lineHeight: 1.6 }}>
              {liveCleared ? (
                <>
                  <strong style={{ color: "var(--a4t-text)" }}>Live account.</strong>{" "}
                  The server has cleared this account. A live order is still sent
                  only when the order gate allows it.
                </>
              ) : (
                <>
                  <strong style={{ color: "var(--a4t-text)" }}>Demo only.</strong>{" "}
                  Live trading is not available in this release. Orders are placed
                  on your active demo account, and you can disconnect it
                  at any time.
                </>
              )}
            </p>
          </section>
        </aside>
      </div>
    </main>
  );
}
