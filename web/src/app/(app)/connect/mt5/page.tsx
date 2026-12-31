"use client";
import { useState } from "react";
import { Copy, Plug } from "lucide-react";
import { plainError } from "@/components/app/plain";
import { api, type Mt5Status } from "@/lib/api";
import { invalidateBrokerViews, useRead } from "@/lib/use-api";
import { ErrorNotice, Spinner } from "@/components/app/state";

const BOT_URL = "https://apex4traders-api.onrender.com";

/**
 * Connecting MT5 — the ApexBridge EA's own onboarding, inside the dashboard.
 *
 * WHY THIS PAGE DID NOT EXIST UNTIL NOW
 *
 * apex/platform/api.py has carried `mt5/connect`, `mt5/activate`,
 * `mt5/status` and `mt5/disconnect` since the P0 review round of PR #6 — but
 * nothing in `web/` ever called them. A client who wanted to trade MT5 had no
 * screen to get a bridge secret from at all, which is exactly what blocked
 * the owner's own demo verification of the EA: there was no secret to paste
 * into it.
 *
 * WHY THE SECRET IS COMPONENT STATE AND NOTHING ELSE
 *
 * `connect()`'s response is the only time this secret exists outside
 * encrypted storage — the server does not keep a display copy and will never
 * answer with it again. Unlike the cTrader OAuth nonce on the sibling
 * `/connect` page, there is no "come back later and finish" step for this
 * one: it is shown, copied, done. So it lives in `useState` alone, never in
 * session/local storage and never logged — a page reload or a navigation
 * away loses it on purpose, same as a password manager's "reveal" button
 * loses its reveal on blur. Regenerating is always available precisely
 * because losing it is not a dead end, just another round trip.
 *
 * WHY "ACTIVATE" IS DISABLED FOR A LIVE-MODE EA HERE, NOT JUST SERVER-SIDE
 *
 * `mt5/status`'s own `canActivate` is true for demo, live or contest alike —
 * the server-side refusal for a live account lives where it belongs, at
 * order dispatch (gates._platform_mode / live_execution.guard_engine_order
 * still only know how to confirm a cTrader account, so a live MT5 order is
 * denied there regardless of what this page does). This page adds a
 * STRICTER client-side rule on top, not a replacement for that: live
 * trading is closed on this deployment, full stop, and a client whose own
 * MT5 terminal happens to be attached to a real account should never be
 * invited to press "Activate" and discover the refusal only afterwards.
 * Tightening, not the only gate — see the server-side comments this
 * mirrors.
 */
export default function ConnectMt5Page() {
  const status = useRead<Mt5Status>("mt5/status", 10_000);
  const data = status.result?.ok ? status.result.data : null;

  const [secret, setSecret] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<"connect" | "activate" | "disconnect" | null>(null);
  const [confirmingDisconnect, setConfirmingDisconnect] = useState(false);

  const isLive = data?.mode === "live";
  // The server's own flag, untouched — see this file's own note above for
  // why a second, stricter check sits on top of it rather than instead.
  const canActivate = Boolean(data?.canActivate) && data?.mode === "demo";

  async function connect() {
    setBusy("connect"); setErr(null);
    const r = await api<{ mt5: { secret: string; provider: string } }>(
      "mt5/connect", { method: "POST" });
    setBusy(null);
    if (!r.ok) return setErr(plainError(r));
    setSecret(r.data.mt5.secret);
    setCopied(false);
    invalidateBrokerViews();
  }

  async function activate() {
    setBusy("activate"); setErr(null);
    const r = await api<{ mt5: { activated: boolean; mode: string } }>(
      "mt5/activate", { method: "POST" });
    setBusy(null);
    if (!r.ok) return setErr(plainError(r));
    invalidateBrokerViews();
  }

  async function disconnect() {
    setBusy("disconnect"); setErr(null);
    const r = await api("mt5/disconnect", { method: "POST" });
    setBusy(null);
    setConfirmingDisconnect(false);
    if (!r.ok) return setErr(plainError(r));
    // A disconnect revokes the secret server-side; nothing still on screen
    // is valid, so the once-shown copy must not linger as if it still were.
    setSecret(null);
    invalidateBrokerViews();
  }

  async function copySecret() {
    if (!secret) return;
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
    } catch {
      // A browser that refuses clipboard access is not a reason to fail the
      // page — the secret is still selectable text in the box underneath.
    }
  }

  function eaTimeframeLabel(minutes: number) {
    const known: Record<number, string> = { 15: "15m", 60: "1h", 240: "4h", 1440: "1d" };
    return known[minutes] ?? `${minutes}m`;
  }

  function syncedText(sec: number | null) {
    if (sec == null) return "never";
    if (sec < 5) return "just now";
    if (sec < 90) return `${Math.round(sec)}s ago`;
    return `${Math.round(sec / 60)}m ago`;
  }

  // The onboarding steps are offered until this account is both linked AND
  // MT5 is the broker it currently trades through. Showing them again to an
  // already-active client would invite a second secret for no reason — the
  // sibling cTrader page has the identical lesson, several times over.
  const showOnboarding = !data?.isCurrentBroker;

  // A secret that exists must always have a way back, even before MT5 is
  // ever activated — a client who generated one and then saw the EA report
  // MODE=REAL (never activatable) had no Disconnect button at all, because
  // this card used to live only in the "already active broker" branch
  // below. Found in Codex's review of commit 9828714/a38a1e3/d9115e7.
  const disconnectCard = data?.linked ? (
    <section className="card">
      <div className="card-head"><h2>Disconnect</h2></div>
      <p className="muted">
        Removes the bridge secret{data?.isCurrentBroker
          ? " and falls back to cTrader as your active broker"
          : ""}. Refused while automation is running through MT5 — stop it
        first.
      </p>
      {!confirmingDisconnect ? (
        <button className="btn btn-danger btn-sm" onClick={() => setConfirmingDisconnect(true)}
                disabled={busy !== null}>
          Disconnect MT5
        </button>
      ) : (
        <div className="btn-row">
          <span className="muted" style={{ fontSize: ".85rem" }}>
            This revokes the EA&apos;s link — the EA will no longer be able to
            sync, and the platform will stop tracking any open MT5 positions
            until you reconnect. Continue?
          </span>
          <button className="btn btn-danger btn-sm" onClick={() => void disconnect()}
                  disabled={busy !== null}>
            {busy === "disconnect" ? "Disconnecting…" : "Yes, disconnect"}
          </button>
          <button className="btn btn-ghost btn-sm" onClick={() => setConfirmingDisconnect(false)}
                  disabled={busy !== null}>
            Cancel
          </button>
        </div>
      )}
    </section>
  ) : null;

  return (
    <main>
      <div className="page-head">
        <div>
          <h1>Connect MetaTrader 5</h1>
          <span className="sub">
            Orders are placed through an EA running on your own MetaTrader.
          </span>
        </div>
      </div>

      <div className="notice notice-accent">
        Your MT5 password stays in MetaTrader. The EA shares your account number and server. The bridge secret
        below only authorises your own EA to relay through our server — it
        cannot move money or see your broker credentials.
      </div>

      {isLive ? (
        <div className="notice notice-error" role="alert">
          Live account detected — live trading is closed on Apex4Traders.
          Only a verified DEMO account can be activated for now.
        </div>
      ) : null}

      <section className="card">
        <div className="card-head"><h2>Status</h2></div>
        {status.loading && !status.result ? <Spinner /> : null}
        {status.result && !status.result.ok
          ? <ErrorNotice error={status.result} onRetry={status.reload} /> : null}
        {data ? (
          !data.linked ? (
            <p className="muted">No MT5 bridge has been connected yet.</p>
          ) : (
            <>
              <p>
                {/* The EA holds a 90-second session lease
                    (mt5_bridge.SESSION_LEASE_SECONDS) — restarting it (a
                    terminal relaunch, a VPS reboot, re-attaching the
                    script) always produces a short gap where the bridge
                    reports disconnected while the new session re-claims
                    the lease. That gap read as "EA offline" exactly like a
                    bridge that has been dead for hours, which is the wrong
                    message right after a restart: nothing is actually
                    wrong, it just takes a few seconds. Only the recent-sync
                    case gets the softer wording; a long-stale sync still
                    reads as offline. */}
                <span className={data.connected ? "pill pill-ok"
                  : data.lastSyncAgoSec != null && data.lastSyncAgoSec < 90 ? "pill pill-accent"
                  : "pill pill-warn"}>
                  {data.connected ? "Connected"
                    : data.lastSyncAgoSec != null && data.lastSyncAgoSec < 90
                      ? "Reconnecting…" : data.lastSyncAgoSec != null ? "Stale" : "Disconnected"}
                </span>{" "}
                {data.mode ? (
                  <span className="pill pill-accent">{data.mode.toUpperCase()}</span>
                ) : (
                  <span className="pill pill-muted">Mode not reported yet</span>
                )}{" "}
                {data.isCurrentBroker
                  ? "MT5 is your active broker. Add or remove instruments in Market Watch. One EA on any chart covers them all."
                  : "MT5 is linked, but cTrader is still your active broker."}
                {/* A linked-but-inactive account used to require scrolling
                    down to Step 3 to find Activate at all — and Step 3 only
                    renders while the onboarding steps are shown, which a
                    returning client who already has a secret may not
                    re-read. Surface the action right next to the status
                    itself, independent of whether a secret is currently on
                    screen; it's a no-op (disabled) until canActivate. */}
                {!data.isCurrentBroker ? (
                  <>
                    {" "}
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => void activate()}
                      disabled={busy !== null || !canActivate}
                      title={canActivate ? undefined : "Needs a verified demo-mode sync from the EA first"}
                    >
                      {busy === "activate" ? "Activating…" : "Activate MT5"}
                    </button>
                  </>
                ) : null}
              </p>
              <p className="muted" style={{ marginTop: ".4rem" }}>
                Last synced {syncedText(data.lastSyncAgoSec)}.
                {data.lastSyncAt ? <time dateTime={new Date(data.lastSyncAt * 1000).toISOString()}>
                  {" "}{new Date(data.lastSyncAt * 1000).toUTCString()}
                </time> : null}
                {!data.connected && data.lastSyncAgoSec != null && data.lastSyncAgoSec < 90
                  ? " Restarting the EA can take up to 90 seconds to reconnect — this is expected, not an error."
                  : ""}
                {data.eaTimeframeMinutes != null
                  ? ` EA timeframe: ${eaTimeframeLabel(data.eaTimeframeMinutes)}.`
                  : ""}
              </p>
              {!data.connected && (
                <p>Check that MT5 is online, ApexBridge is attached to one chart and the bridge URL is allowed under Tools → Options → Expert Advisors. Check the Experts log for sync errors.</p>
              )}
              {data.lastSyncAgoSec != null && data.expectedEaVersion && data.eaVersion !== data.expectedEaVersion && (
                <p role="alert">ApexBridge {data.eaVersion || "(version unknown)"} detected. Download and reattach version {data.expectedEaVersion} for reliable sync.</p>
              )}
              {data.openBlockReason && (
                <p className="notice notice-warn" role="alert">{data.openBlockReason} You can still close positions and change stops.</p>
              )}
              {data.accountMismatch && (
                <p role="alert">Switch MT5 back to the activated demo login and server before restarting automation.</p>
              )}
              {data.needsReconciliation && (
                <p role="alert">A trade command is unconfirmed. Keep the original terminal online and check positions and deal history before retrying. Contact support if it stays unresolved.</p>
              )}
              {/* The EA's TIMEFRAME input defaults to M5
                  (mt5/ApexBridge.mq5), independent of whatever timeframe a
                  client's strategy picks in the Trade wizard — nothing
                  used to tell them the two can disagree, and
                  MT5Broker.get_candles refuses outright when they do.
                  Surfacing it here, not just on the Trade page, catches a
                  client who installs the EA before ever opening the
                  wizard. */}
              {data.eaTimeframeMinutes === 5 ? (
                <p className="muted" style={{ marginTop: ".4rem", fontSize: ".82rem" }}>
                  Your EA is using the default M5 timeframe. If the
                  strategy you run through Trade uses a different one,
                  update the EA&rsquo;s Timeframe input to match —
                  otherwise it cannot read candles for that strategy.
                </p>
              ) : null}
            </>
          )
        ) : null}
      </section>

      {secret ? (
        <section className="card">
          <div className="card-head"><h2>Your bridge secret</h2></div>
          <div className="notice notice-warn" role="alert">
            Shown only once. Copy it now and paste it into the EA&rsquo;s{" "}
            <code className="mono">Secret</code> input — it will not be shown
            again. Regenerating later replaces it and disconnects any EA
            still using this one.
          </div>
          <div className="btn-row" style={{ alignItems: "stretch" }}>
            <code className="mono" style={{
              flex: 1, background: "#000", border: "var(--a4t-border)",
              borderRadius: 10, padding: ".6rem .8rem", overflowX: "auto",
              whiteSpace: "nowrap", userSelect: "all",
            }}>
              {secret}
            </code>
            <button className="btn btn-sm" onClick={() => void copySecret()}>
              <Copy className="ico" aria-hidden /> {copied ? "Copied" : "Copy"}
            </button>
          </div>
          {/* A lost or mistyped secret used to be a dead end — nothing on this
              page offered a way back once the once-only reveal had scrolled
              past. Regenerating is the same call as Step 1; the only cost is
              that the EA's old paste stops working, which it would anyway if
              it never got pasted correctly in the first place. */}
          <p className="muted" style={{ marginTop: ".6rem", fontSize: ".82rem" }}>
            Secret not working?{" "}
            <button
              type="button"
              className="link-btn"
              style={{
                background: "none", border: "none", padding: 0,
                color: "inherit", textDecoration: "underline", cursor: "pointer",
                font: "inherit",
              }}
              onClick={() => void connect()}
              disabled={busy !== null}
            >
              Regenerate
            </button>
          </p>
        </section>
      ) : null}

      {showOnboarding ? (
        <>
          <section className="card">
            <div className="card-head">
              <h2>Step 1 — Get a bridge secret</h2>
              <span className="pill pill-accent">1 of 3</span>
            </div>
            <p className="muted">
              Generates a secret for your EA. Shown once here — paste it into
              MetaTrader right away.
            </p>
            <button className="btn" onClick={() => void connect()} disabled={busy !== null}>
              {busy === "connect" ? "Generating…"
                : secret ? "Generate new secret" : "Generate bridge secret"}
            </button>
          </section>

          <section className="card">
            <div className="card-head"><h2>Step 2 — Install the EA</h2></div>
            <ol style={{ margin: ".4rem 0 0", paddingLeft: "1.2rem" }}>
              <li style={{ marginBottom: ".5rem" }}>
                Copy <code className="mono">ApexBridge.mq5</code> into your
                MetaTrader <code className="mono">MQL5\Experts</code> folder
                (File &rarr; Open Data Folder). Compile it in MetaEditor (F7).
              </li>
              <li style={{ marginBottom: ".5rem" }}>
                Tools &rarr; Options &rarr; Expert Advisors &rarr; check
                &ldquo;Allow WebRequest for listed URL&rdquo; and add:
                <div className="btn-row" style={{ marginTop: ".4rem" }}>
                  <code className="mono" style={{
                    background: "#000", border: "var(--a4t-border)",
                    borderRadius: 8, padding: ".4rem .6rem",
                  }}>
                    {BOT_URL}
                  </code>
                </div>
              </li>
              <li style={{ marginBottom: ".5rem" }}>
                Open Market Watch (Ctrl+M) and add the instruments you want to trade.
                Attach <strong>ApexBridge {data?.expectedEaVersion ?? "2.25"}</strong> once to any chart.
                Set the EA timeframe to match your strategy (M5 by default). Paste the bridge secret from Step 1 into
                the EA&rsquo;s <code className="mono">Secret</code> input.
              </li>
              <li>Enable the <strong>Algo Trading</strong> toolbar button.</li>
            </ol>
          </section>

          <section className="card">
            <div className="card-head"><h2>Step 3 — Activate MT5</h2></div>
            {isLive ? (
              <p className="muted">
                This EA is attached to a live account. Activation stays
                disabled until it is attached to a verified demo account —
                live trading is closed on this deployment.
              </p>
            ) : data?.mode !== "demo" ? (
              <p className="muted">
                Waiting for the EA to sync a verified account mode. Make sure
                it is running in MetaTrader with Algo Trading enabled.
              </p>
            ) : (
              <p className="muted">
                The EA has reported a verified demo account. Activating makes
                MT5 the broker your rules and automation trade through.
              </p>
            )}
            <button className="btn btn-ghost" onClick={() => void activate()}
                    disabled={busy !== null || !canActivate}>
              {busy === "activate" ? "Activating…" : "Activate MT5 as my broker"}
            </button>
          </section>

          {disconnectCard}
        </>
      ) : (
        <>
          <section className="card">
            <div className="card-head"><h2>Regenerate bridge secret</h2></div>
            <p className="muted">
              Only if you need to re-paste it (a new install, or you lost it).
              This invalidates the old secret immediately.
            </p>
            <button className="btn btn-ghost btn-sm" onClick={() => void connect()}
                    disabled={busy !== null}>
              {busy === "connect" ? "Generating…" : "Generate new secret"}
            </button>
          </section>

          {disconnectCard}
        </>
      )}

      {err ? <div className="notice notice-error" role="alert">{err}</div> : null}

      {!data?.linked && !secret ? (
        <p className="muted" style={{ marginTop: "1rem" }}>
          <Plug className="ico" aria-hidden style={{ marginRight: 4 }} />
          Prefer cTrader instead? <a href="/connect">Connect cTrader</a>.
        </p>
      ) : null}
    </main>
  );
}
