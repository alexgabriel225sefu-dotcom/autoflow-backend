"use client";
/**
 * The persistent status strip.
 *
 * On every screen it answers the three questions an operator actually has:
 * which account is selected, whether it is demo or live, and whether anything
 * is running. Those used to live only on the dashboard, which meant that from
 * the journal or the rule page you could not tell whether automation was on.
 *
 * Every chip here is either a fact the API confirmed or an explicit "not
 * connected". Nothing is optimistic, and nothing is filled in while a request
 * is still out — an unknown state renders as unknown.
 */
import {
  Ban, CircleDashed, CircleHelp, Clock, FlaskConical, Link2, Moon, Pause, Play,
  Plug, Radio, ShieldAlert, ShieldCheck, Square, type LucideIcon,
} from "lucide-react";
import type { AutomationState, CtraderStatus, Me, Mt5Status } from "@/lib/api";
import type { ApiResult } from "@/lib/api";

type Tone = "long" | "short" | "accent" | "neutral";

/** One line icon per chip; never an emoji. Decorative: the label carries the meaning. */
function Mark({ icon: Icon }: { icon: LucideIcon }) {
  return <Icon className="status-icon" size={13} strokeWidth={2} aria-hidden="true" />;
}

function Chip({
  tone, live, label, value, href, title, icon,
}: {
  tone?: Tone; live?: boolean; label: string; value: React.ReactNode;
  href?: string; title?: string; icon?: LucideIcon;
}) {
  const body = (
    <>
      <span className="dot" data-tone={tone ?? "neutral"} data-live={live ? "true" : undefined} />
      {icon ? <Mark icon={icon} /> : null}
      <span>{label}</span>
      <strong>{value}</strong>
    </>
  );
  return href
    ? <a className="stat-chip" data-tone={tone ?? "neutral"} href={href} title={title}>{body}</a>
    : <span className="stat-chip" data-tone={tone ?? "neutral"} title={title}>{body}</span>;
}

/* A read that failed is not a read still in flight.
 *
 * Both used to arrive here as a null payload and both rendered the loading
 * shimmer, so a 503 from the API read on screen as "still loading", for ever.
 * That is the same mistake as rendering it as "not connected", just quieter:
 * the strip claims a state it does not have. An unknown state now says so. */
function Unknown({ label, title }: { label: string; title: string }) {
  return <Chip label={label} value="Unknown" title={title} icon={CircleHelp} />;
}

export function StatusBar({
  me, ct, mt5, auto,
}: {
  me: ApiResult<Me> | null;
  ct: ApiResult<CtraderStatus> | null;
  mt5?: ApiResult<Mt5Status> | null;
  auto: ApiResult<AutomationState> | null;
}) {
  const account = ct?.ok ? ct.data : null;
  const mt5Data = mt5?.ok ? mt5.data : null;
  // MT5 being the active broker is a fact the EA bridge reports, not a guess
  // from account counts — this strip used to show the cTrader account (or
  // "Not connected") even while a client's rule and every order were going
  // through MT5, because it never asked mt5/status at all.
  const mt5Active = mt5Data?.isCurrentBroker === true;
  // A result that arrived and said no is a third state, distinct from both
  // "we have an answer" and "we are still asking".
  const ctFailed = ct != null && !ct.ok;
  const autoFailed = auto != null && !auto.ok;
  const selected = account?.selected ?? null;
  const running = auto?.ok ? auto.data : null;
  // A guard with no report, while the loop is idling through the weekend close
  // window. Said as such; any other silence keeps the plain "No report yet".
  const idleForWeekend = running?.riskGuard?.state === "unknown"
    && running.marketClosed === true;
  // The loop is up, and the weekend window says it is idle. PR 66 already
  // refuses to call a dead loop "running". Calling an idle weekend loop
  // RUNNING contradicts the Risk Guard chip on the same strip.
  const marketIdle = running?.state === "running" && running.marketClosed === true;
  const licence = me?.ok ? me.data.licence.state : null;

  return (
    <div className="statusbar" role="status" aria-label="Platform status">
      {/* Account. "Not connected" is a fact from the API, never a placeholder
          shown while we wait. MT5, when it's the active broker, takes this
          slot instead of cTrader — a client trading through MT5 should never
          see a cTrader account number (or "Not connected") here while MT5 is
          actually what their orders go through. */}
      {mt5 && !mt5.ok ? (
        <Unknown label="Account" title="Could not confirm the active platform" />
      ) : mt5 === null ? (
        <Chip icon={Clock} label="Account" value="Checking…" />
      ) : mt5Active ? (
        <Chip
          href="/connect/mt5"
          tone={mt5Data?.mode === "live" ? "short" : "long"}
          live={mt5Data?.mode === "live"}
          icon={mt5Data?.mode === "live" ? Radio : FlaskConical}
          label={mt5Data.mode === "live" ? "MT5 · Live account"
            : mt5Data.mode === "demo" ? "MT5 · Demo account" : "MT5 account"}
          value={mt5Data?.connected ? "Connected" : "EA offline"}
          title={mt5Data?.connected
            ? undefined
            : "The EA bridge has not synced recently — balance and positions may be stale"}
        />
      ) : account === null ? (
        ctFailed ? (
          <Unknown label="Account"
                   title="The platform could not read your broker link just now — this is not a statement that nothing is connected" />
        ) : (
          <Chip icon={Clock} label="Account" value={<span className="skel" style={{ width: 52, display: "inline-block" }} />} />
        )
      ) : !account.connected ? (
        <a className="stat-chip" href="/connect">
          <Mark icon={Plug} />
          <span>Account</span><strong>Not connected</strong>
        </a>
      ) : account.needsReconnect ? (
        <a className="stat-chip" href="/connect" data-tone="short">
          <Mark icon={Plug} />
          <span>cTrader</span><strong>Reconnect</strong>
        </a>
      ) : selected ? (
        <Chip
          href="/accounts"
          tone={selected.mode === "live" ? "short" : "long"}
          live={selected.mode === "live"}
          icon={selected.mode === "live" ? Radio : FlaskConical}
          label={selected.mode === "live" ? "cTrader · Live account" : "cTrader · Demo account"}
          value={<span className="mono">#{selected.ctid}</span>}
        />
      ) : (
        <Chip href="/accounts" icon={CircleDashed} label="Account" value="No account selected" />
      )}

      {/* Automation. The single most consequential thing on the screen. */}
      {running === null ? (
        autoFailed ? (
          <Unknown label="Automation"
                   title="The platform could not read whether automation is running — do not read this as stopped" />
        ) : (
          <Chip icon={Clock} label="Automation" value={<span className="skel" style={{ width: 44, display: "inline-block" }} />} />
        )
      ) : (
        <Chip
          href={running.ruleDocId ? `/rules/${running.ruleDocId}` : "/rules"}
          tone={marketIdle ? "neutral" : running.state === "running" ? "accent" : "neutral"}
          live={running.state === "running" && !marketIdle}
          icon={marketIdle ? Moon
            : running.state === "running" ? Play
            : running.state === "blocked" ? Ban
            : running.state === "paused" ? Pause
            : Square}
          label="Automation"
          value={marketIdle ? "Market closed"
            : running.state === "blocked" ? "Blocked"
            : running.state === "running" ? "Running"
            : running.state.charAt(0).toUpperCase() + running.state.slice(1)}
          title={marketIdle
            ? (running.marketMessage ?? "The market is closed, so the loop is idle.")
            : running.blockReason ?? running.levelBlurb ?? undefined}
        />
      )}
      {running?.marketMessage ? (
        <span className="stat-chip" title={running.marketMessage}>
          <Mark icon={Moon} />
          <span>{running.marketMessage}</span>
        </span>
      ) : null}

      {/* WHAT "RUNNING" MEANS. The three engine levels differ by whether a
          setup becomes an order, and this strip showed the same RUNNING for
          all of them — so a client at Signals Only, whose loop places nothing
          by design, read the most consequential chip on the screen as "it is
          trading for me".

          Only shown for a level that does NOT execute, because that is the
          case where the state alone misleads. `levelExecutes` is the server's
          answer, not a list of level names kept here: which levels place
          orders is decided by the engine and must be read from it. */}
      {running?.state === "running" && running.levelExecutes === false ? (
        <Chip label="Level" value={running.levelLabel ?? running.level ?? "Unknown"}
              title={running.levelBlurb
                ?? "This level does not place orders — it reports setups and leaves the trade to you."} />
      ) : null}

      {/* THE RISK GUARD, as the loop last reported it. Shown only while a loop
          exists to have reported: a stopped account has no report, and a chip
          saying "no report" there would be noise rather than information.
          "unknown" is its own wording and is never drawn as "active" — a guard
          that has not spoken has not said yes. */}
      {running && running.state !== "stopped" && running.riskGuard ? (
        <Chip
          label="Risk Guard"
          tone={running.riskGuard.state === "holding" ? "short"
            : running.riskGuard.state === "ok" ? "long" : "neutral"}
          icon={running.riskGuard.state === "holding" ? ShieldAlert
            : running.riskGuard.state === "ok" ? ShieldCheck
            : idleForWeekend ? Moon : Clock}
          value={running.riskGuard.state === "holding" ? "Holding"
            : running.riskGuard.state === "ok" ? "Active"
              : idleForWeekend ? "Market closed" : "No report yet"}
          title={running.riskGuard.state === "holding"
            ? (running.riskGuard.reasons.join("; ") || "A risk limit was hit.")
            : running.riskGuard.state === "unknown"
              ? (idleForWeekend
                ? "The market is closed for the weekend, so the loop is idle and has not reported. It reports again after the market reopens. This is not a statement that the guard is fine."
                : "The guard has not reported yet. This is not a statement that it is fine.")
              : undefined}
        />
      ) : null}

      {licence && licence !== "active" ? (
        <a className="stat-chip" href="/license" style={{ color: "var(--a4t-short)" }}>
          <Mark icon={ShieldAlert} />
          <span>Licence</span><strong style={{ color: "inherit" }}>{licence}</strong>
        </a>
      ) : null}

      {/* The broker link itself, separate from which account is selected:
          "connected but nothing selected" and "not connected" need
          different actions from the reader. */}
      {account?.connected ? (
        <a className="stat-chip" data-tone="long" href="/accounts">
          <span className="dot" data-tone="long" data-live="true" />
          <Mark icon={Link2} />
          <span>cTrader</span><strong>Linked</strong>
        </a>
      ) : null}

      <span style={{ flex: 1 }} />

      {/* Stated on every screen, not only in a footer: this release does not
          trade live, and that is a property of the product, not a setting. */}
      <span className="stat-chip" title="Live trading is not enabled in this release">
        <Mark icon={FlaskConical} />
        <span>Live trading not enabled</span>
      </span>
    </div>
  );
}
