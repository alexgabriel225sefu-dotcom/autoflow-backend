"use client";

import { useMemo, useState } from "react";
import type { Candle } from "@/lib/api";
import { PriceChart } from "@/components/chart/price-chart";
import type { ChartMarker, PositionOverlay } from "@/components/chart/chart-data";

type Pips = { gross: number; spread: number; slippage: number; commission: number; swap: number; net: number };

export type BacktestTrade = {
  index: number; exitIndex: number; timestamp?: number; exitTimestamp?: number;
  side: "BUY" | "SELL"; entry: number; exit: number; stop?: number | null; target?: number | null;
  exitReason: string; nights?: number | null; pips: Pips;
};

export type BacktestResult =
  | { status: "unavailable"; reason: string }
  | {
    status: "ok"; symbol: string; timeframe: string; candles: Candle[];
    tradeCount: number; signalsWithoutStop?: number; skippedCandles?: number; mostRefusals?: string | null;
    trades: BacktestTrade[]; pips: Pips; profitFactor?: number | null;
    longestLosingStreak?: number | null;
    assumptions: Record<string, unknown>; notModelled: string[];
  };
type Ran = Extract<BacktestResult, { status: "ok" }>;

/** A signed number of pips, to one decimal. */
export const pips = (n: number) => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(1)}`;
const day = (t?: number) => typeof t === "number"
  ? new Date(t * 1000).toISOString().replace("T", " ").slice(0, 16) : "—";
const tone = (n: number) => (n > 0 ? "var(--a4t-long)" : n < 0 ? "var(--a4t-short)" : undefined);
const REASONS: Record<string, string> = { stop: "Stop", target: "Target", "rule exit": "Rule exit",
  "still open at the end of the data": "Still open" };

/** One arrow where a trade opened and one dot, with its result, where it closed. */
export function tradeMarkers(trades: readonly BacktestTrade[], labels: boolean): ChartMarker[] {
  return trades.flatMap((t): ChartMarker[] => {
    if (typeof t.timestamp !== "number" || typeof t.exitTimestamp !== "number") return [];
    const buy = t.side === "BUY";
    return [
      { time: t.timestamp, label: labels ? (buy ? "Buy" : "Sell") : "", tone: buy ? "long" : "short",
        shape: buy ? "arrowUp" : "arrowDown", at: buy ? "below" : "above" },
      { time: t.exitTimestamp, label: labels ? pips(t.pips.net) : "",
        tone: t.pips.net > 0 ? "long" : t.pips.net < 0 ? "short" : "neutral",
        shape: "circle", at: buy ? "above" : "below" },
    ];
  });
}

/** Running net pips, and the deepest fall from a peak, in the order trades closed. */
export function runningPips(trades: readonly BacktestTrade[]) {
  let total = 0, peak = 0, worst = 0;
  const points = trades.map((t) => {
    total += t.pips.net;
    peak = Math.max(peak, total);
    worst = Math.max(worst, peak - total);
    return total;
  });
  return { points, worst };
}

function Stat({ label, value, color }: { label: string; value: string; color?: string }) {
  return <div className="stat"><span className="stat-top">{label}</span><strong className="stat-value" style={{ color }}>{value}</strong></div>;
}

/** Before costs, each cost, and what is left. The step the headline hides. */
function Costs({ p }: { p: Pips }) {
  const rows: [string, number][] = [
    ["Before costs", p.gross], ["Spread", p.spread], ["Slippage", p.slippage],
    ["Commission", p.commission], ["Swap", p.swap], ["After costs", p.net],
  ];
  const most = Math.max(...rows.map(([, n]) => Math.abs(n)), 1);
  return (
    <div role="table" aria-label="From gross to net, in pips">
      {rows.map(([label, n], i) => (
        <div role="row" key={label} style={{
          display: "grid", gridTemplateColumns: "7rem 1fr 5rem", gap: ".75rem", alignItems: "center",
          padding: ".3rem 0", fontWeight: i === 0 || i === 5 ? 600 : 400,
          borderTop: i === 5 ? "1px solid var(--a4t-line)" : undefined,
        }}>
          <span role="rowheader">{label}</span>
          <span aria-hidden style={{ height: 8, borderRadius: 4, background: "var(--a4t-line-soft)" }}>
            <span style={{ display: "block", height: "100%", borderRadius: 4, width: `${(Math.abs(n) / most) * 100}%`,
              background: tone(n) ?? "transparent" }} />
          </span>
          <span role="cell" className="mono" style={{ textAlign: "right", color: tone(n) }}>{pips(n)}</span>
        </div>
      ))}
    </div>
  );
}

function assumptions(r: Ran): string[] {
  const a = r.assumptions;
  const swap = (n: unknown) => (typeof n === "number" ? `${pips(n)} pips a night` : "not entered");
  return [
    `Decisions use closed bars only. A trade opens at ${a.entry}.`,
    `Stop: ${a.stop}. Target: ${a.target}.`,
    `A bar that reaches both the stop and the target is ${a.sameBarStopAndTarget}.`,
    `Spread ${a.spreadPips} pips (${a.spreadSource}), slippage ${a.slippagePips} pips and commission ${a.commissionPips} pips per trade.`,
    `Swap: buy ${swap(a.swapLongPips)}, sell ${swap(a.swapShortPips)}, charged ${a.swapCharged}.`,
    `Positions: ${a.positions}.`,
  ];
}

/** Net pips added up trade by trade. */
function Running({ points }: { points: number[] }) {
  const lo = Math.min(0, ...points), hi = Math.max(0, ...points);
  const x = (i: number) => (i / points.length) * 100;
  const y = (v: number) => 38 - ((v - lo) / (hi - lo || 1)) * 36;
  return (
    <svg viewBox="0 0 100 40" preserveAspectRatio="none" width="100%" height={110} role="img"
      aria-label={`Running result: ${pips(points.at(-1) ?? 0)} pips after ${points.length} trades`}>
      <line x1="0" x2="100" y1={y(0)} y2={y(0)} stroke="var(--a4t-line)" vectorEffect="non-scaling-stroke" />
      <polyline points={[0, ...points].map((v, i) => `${x(i)},${y(v)}`).join(" ")} fill="none"
        stroke={tone(points.at(-1) ?? 0) ?? "var(--a4t-text)"} strokeWidth={2} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

const PAGE = 10;

export function BacktestResultCard({ result }: { result: BacktestResult }) {
  if (result.status === "unavailable") {
    return <div className="notice notice-error" role="alert"><strong>Market data could not be read</strong><p className="muted">{result.reason}</p></div>;
  }
  // A new run starts again with nothing selected.
  return <Ran key={`${result.symbol}|${result.timeframe}|${result.candles[0]?.time}|${JSON.stringify(result.assumptions)}`} r={result} />;
}

function Ran({ r }: { r: Ran }) {
  const [picked, setPicked] = useState<number | null>(null);
  const [all, setAll] = useState(false);
  const markers = useMemo(() => tradeMarkers(r.trades, r.trades.length <= 30), [r.trades]);
  const run = useMemo(() => runningPips(r.trades), [r.trades]);
  const trade = picked === null ? null : r.trades[picked];
  const lines = useMemo((): PositionOverlay[] => {
    if (!trade) return [];
    const of = [["entry", trade.entry, "Entry"], ["stop", trade.stop, "Stop"], ["target", trade.target, "Target"]] as const;
    return [{ positionId: String((picked ?? 0) + 1), side: trade.side, units: 0, missing: [],
      lines: of.flatMap(([kind, price, title]) => (typeof price === "number"
        ? [{ key: `${trade.index}:${kind}`, kind, price, title }] : [])) }];
  }, [trade, picked]);
  const focus = useMemo(() => (trade ? { from: trade.index - 25, to: trade.exitIndex + 25 } : null), [trade]);
  const wins = r.trades.filter((t) => t.pips.net > 0).length;
  const digits = r.symbol.includes("JPY") || r.symbol.startsWith("XAU") ? 3 : 5;
  const rows = r.trades.map((t, i) => ({ t, i })).slice(all ? 0 : -PAGE).reverse();
  return (
    <section className="card" aria-live="polite" aria-label="Backtest result"
      style={{ display: "grid", gap: "1rem", gridTemplateColumns: "minmax(0, 1fr)" }}>
      <p className="muted">
        {r.symbol.replace("_", "")} · {r.timeframe} · {r.candles.length} closed bars, {day(r.candles[0]?.time)} to {day(r.candles.at(-1)?.time)} UTC
      </p>
      <PriceChart candles={r.candles} symbol={r.symbol} timeframe={r.timeframe} markers={markers}
        positions={lines} focus={focus} height={380} />
      {!r.tradeCount ? (
        <p className="empty">
          No trade would have opened in this window.
          {r.mostRefusals ? ` Most often: ${r.mostRefusals}.` : ""}
        </p>
      ) : (
        <>
          <div className="grid grid-3">
            <Stat label="After costs" value={`${pips(r.pips.net)} pips`} color={tone(r.pips.net)} />
            <Stat label="Trades" value={`${r.tradeCount} (${wins} won)`} />
            <Stat label="Deepest fall" value={`${run.worst.toFixed(1)} pips`} />
          </div>
          {r.tradeCount < 30 ? <p className="notice" role="note">Only {r.tradeCount} trade{r.tradeCount === 1 ? "" : "s"}. That is too few to judge a strategy.</p> : null}
          <h2>Running result</h2>
          <Running points={run.points} />
          <h2>What the costs take</h2>
          <Costs p={r.pips} />
          <h2>Trades</h2>
          <p className="muted">Choose a trade to see its entry, stop and target on the chart.</p>
          <div className="tbl-wrap"><div className="scroll-x"><table className="tbl">
            <thead><tr><th>Opened (UTC)</th><th>Side</th><th className="num">Entry</th><th className="num">Exit</th><th>Closed by</th><th className="num">Costs</th><th className="num">Result, pips</th></tr></thead>
            <tbody>{rows.map(({ t, i }) => (
              <tr key={i} aria-selected={picked === i}>
                <td><button type="button" className="btn btn-ghost btn-sm" aria-pressed={picked === i}
                  onClick={() => setPicked(picked === i ? null : i)}>{day(t.timestamp)}</button></td>
                <td className={t.side === "BUY" ? "side-long" : "side-short"}>{t.side === "BUY" ? "Buy" : "Sell"}</td>
                <td className="mono num">{t.entry.toFixed(digits)}</td><td className="mono num">{t.exit.toFixed(digits)}</td>
                <td>{REASONS[t.exitReason] ?? t.exitReason}{t.nights ? ` · ${t.nights} night${t.nights === 1 ? "" : "s"}` : ""}</td>
                <td className="mono num">{pips(t.pips.net - t.pips.gross)}</td>
                <td className="mono num" style={{ color: tone(t.pips.net) }}>{pips(t.pips.net)}</td>
              </tr>
            ))}</tbody>
          </table></div></div>
          {r.trades.length > PAGE ? <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAll(!all)}>
            {all ? `Show the last ${PAGE}` : `Show all ${r.trades.length}`}</button> : null}
        </>
      )}
      {r.signalsWithoutStop ? <p className="muted">{r.signalsWithoutStop} signal(s) were not traded: too few bars before them to place an ATR stop.</p> : null}
      <details>
        <summary>How this was worked out, and what it leaves out</summary>
        <ul className="plain-list">{assumptions(r).map((x) => <li key={x}>{x}</li>)}</ul>
        <p>Not included: {r.notModelled.join("; ")}.</p>
      </details>
    </section>
  );
}
