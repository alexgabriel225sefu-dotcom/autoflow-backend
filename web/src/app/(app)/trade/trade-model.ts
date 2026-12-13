import type {
  BrokerSymbol, CtraderStatus, Execution, MinLotRead, Mt5Status, RiskPreviewRead, RuleDoc,
  StrategyPreset, SymbolsRead,
} from "@/lib/api";
import { BLANK, toDoc } from "@/components/app/rule-form";
import { presetRuleBody } from "../rules/new/strategy/catalog";

/**
 * The decisions behind the Trade page, kept out of the component so they can
 * be tested without a DOM, a session or an API.
 *
 * THE PRODUCT IN ONE SENTENCE
 *
 * A client does not write rules. They pick an instrument, pick one of the
 * engine's own strategies, say how much they are willing to risk, and start.
 * Everything below is the arithmetic and the bookkeeping of that, and none of
 * it invents a fact: the strategies and what they refuse come from the server,
 * the account and the live gate come from the server, and the money figures
 * are labelled as an estimate from a number the client typed.
 */

/**
 * What this platform trades: forex with a USD leg, and metals. The same
 * allowlist the server enforces (`forex.is_tradeable`), written out as a menu.
 *
 * INDICES ARE NOT HERE ON PURPOSE. They need per-exchange trading calendars the
 * engine does not have, and offering one would be a choice the server then
 * refuses far from where the client made it. If the engine gains them, this
 * list is the one place that needs to change.
 */
export const SYMBOLS = [
  { id: "EURUSD", label: "EUR/USD", group: "Forex" },
  { id: "GBPUSD", label: "GBP/USD", group: "Forex" },
  { id: "USDJPY", label: "USD/JPY", group: "Forex" },
  { id: "USDCHF", label: "USD/CHF", group: "Forex" },
  { id: "AUDUSD", label: "AUD/USD", group: "Forex" },
  { id: "USDCAD", label: "USD/CAD", group: "Forex" },
  { id: "NZDUSD", label: "NZD/USD", group: "Forex" },
  { id: "XAUUSD", label: "Gold", group: "Metals" },
  { id: "XAGUSD", label: "Silver", group: "Metals" },
] as const;

/** The class names a client reads. A class not named here is shown under the
 *  server's own id, capitalised, so the list never hides one it has not heard of. */
export const CLASS_LABELS: Record<string, string> = {
  forex: "Forex", metal: "Metals", forex_cross: "Forex crosses",
  index: "Indices", stock: "Stocks", other: "Other",
};

/** How many rows are drawn at once. A broker lists hundreds or thousands. */
export const ROW_LIMIT = 80;

export type SymbolView = {
  /** Where the list came from: the broker's own, or the engine's fallback. */
  source: "broker" | "engine";
  rows: BrokerSymbol[];
  /** Matches before the row limit, so "showing 80 of 412" can be said. */
  matches: number;
  /** Everything the broker lists, and how much of it the engine cannot trade yet. */
  total: number;
  unsupported: number;
  classes: { id: string; label: string; count: number }[];
};

/**
 * The instrument list the Market block draws.
 *
 * The broker's own list when it was read, with every entry shown (the ones the
 * engine cannot trade yet are marked, not hidden). When the read did not
 * succeed the fallback is the engine's own allowlist and the page says so: an
 * empty menu would read as "your broker offers nothing".
 *
 * With no search and "show all" off, only what can be traded is listed, so a
 * client is not scrolling a thousand disabled stocks to find EUR/USD. A search
 * always looks across everything, because "AAPL" typed in should find AAPL and
 * say why it is not available yet.
 */
export function symbolView(
  read: SymbolsRead | null, query: string, cls: string, showAll: boolean,
): SymbolView {
  const fromBroker = !!read && read.status === "ok" && Array.isArray(read.symbols);
  const all: BrokerSymbol[] = fromBroker
    ? (read!.symbols as BrokerSymbol[])
    : SYMBOLS.map((s) => ({
        id: s.id, class: s.group === "Metals" ? "metal" : "forex",
        tradeable: true, reason: null,
      }));
  const q = query.trim().toUpperCase().replace(/[^A-Z0-9]/g, "");
  const counts = new Map<string, number>();
  for (const s of all) counts.set(s.class, (counts.get(s.class) ?? 0) + 1);
  const matching = all.filter((s) =>
    (cls === "all" || s.class === cls)
    && (q === "" || s.id.includes(q))
    && (showAll || q !== "" || s.tradeable));
  return {
    source: fromBroker ? "broker" : "engine",
    rows: matching.slice(0, ROW_LIMIT),
    matches: matching.length,
    total: all.length,
    unsupported: all.filter((s) => !s.tradeable).length,
    classes: [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .map(([id, count]) => ({ id, label: CLASS_LABELS[id] ?? id.charAt(0).toUpperCase() + id.slice(1), count })),
  };
}

/** A method the client built from conditions, loaded from their own rule. */
export type CustomMethod = {
  ruleDocId: string;
  name: string;
  entry: unknown;
  exit: unknown;
  sides: string;
};

export const TIMEFRAME_CHOICES = ["15m", "1h", "4h", "1d"] as const;

/** Minutes per timeframe choice, the same mapping the MT5 bridge's own
 *  `_interval_minutes` uses server-side — kept here so the wizard can warn
 *  about a mismatch with the EA's chart before Start, instead of only
 *  finding out from a refused candle read after it. */
const TIMEFRAME_MINUTES: Record<string, number> = {
  "15m": 15, "1h": 60, "4h": 240, "1d": 1440,
};

/**
 * The warning to show when the chosen timeframe does not match the MT5 EA
 * chart's own timeframe, or null when they agree or there's nothing to
 * compare yet (no EA sync, or not an MT5 account at all).
 */
export function mt5TimeframeWarning(
  timeframe: string, eaTimeframeMinutes: number | null | undefined,
): string | null {
  if (eaTimeframeMinutes == null) return null;
  const chosen = TIMEFRAME_MINUTES[timeframe];
  if (chosen == null || chosen === eaTimeframeMinutes) return null;
  const eaLabel = Object.entries(TIMEFRAME_MINUTES)
    .find(([, m]) => m === eaTimeframeMinutes)?.[0]
    ?? `${eaTimeframeMinutes}m`;
  return `Your MT5 EA is set to ${eaLabel}, but this strategy runs on `
    + `${timeframe}. Set the EA's Timeframe input to ${timeframe} to receive candles.`;
}

/** Risk per trade, as quick picks. Anything else is typed. */
export const RISK_PICKS = ["0.25", "0.5", "1"] as const;

/** The platform's own ceilings, shown so a choice above them is not a surprise.
 *  The server is what enforces them; these only explain. */
export const LIVE_RISK_CAP = 1;
export const DAILY_LOSS_CEILING = 4;

export type TradeChoice = {
  symbol: string;
  timeframe: string;
  /** One of the engine's ready-made strategies, or null. */
  strategy: StrategyPreset | null;
  /** The client's own method (entry and exit conditions), or null. Exactly
   *  one of `strategy` and `custom` is set once a method is chosen. */
  custom: CustomMethod | null;
  /** Percent of balance risked on one trade, as typed. */
  riskPercent: string;
  /** Percent of the day's opening balance at which the day stops. */
  dailyLossPercent: string;
  /** signals | approval | full, or "" while nothing is chosen. */
  level: string;
  /** Optional, typed by the client, used ONLY for the estimate. */
  accountSize: string;
  /** Other instruments recorded on the rule. This release trades `symbol` only. */
  also: string[];
  /** Account currency allocated to this automation. Saved, and enforced. */
  capitalAllocated: string;
  maxOpenPositions: string;
  stopLossPips: string;
  takeProfitPips: string;
  /** Which account the setup should run on. Empty until the account step. */
  account: "" | "demo" | "live";
};

export const EMPTY_CHOICE: TradeChoice = {
  symbol: "", timeframe: "1h", strategy: null, custom: null,
  riskPercent: "1", dailyLossPercent: "2", level: "", accountSize: "",
  also: [], capitalAllocated: "", maxOpenPositions: "1",
  stopLossPips: "20", takeProfitPips: "40", account: "",
};

const num = (v: string): number | null => {
  const t = (v ?? "").trim();
  if (t === "") return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
};

/** Round to cents. Money is shown to the cent and never beyond. */
const cents = (n: number) => Math.round(n * 100) / 100;

/**
 * What the choices could cost, in money.
 *
 * AN ESTIMATE FROM WHAT THE CLIENT TYPED. The platform does not hand the
 * browser the broker balance, so there is no real balance to multiply. The
 * figure is "the most one trade is sized to lose" and "the day's stop", both
 * of which are limits, never a forecast of anything. Null when the size or the
 * percentage is not a usable number, so the screen shows a dash and not zero.
 */
export function riskAmounts(c: Pick<TradeChoice,
  "accountSize" | "riskPercent" | "dailyLossPercent">) {
  const size = num(c.accountSize);
  const risk = num(c.riskPercent);
  const day = num(c.dailyLossPercent);
  const ok = size !== null && size > 0;
  return {
    perTrade: ok && risk !== null && risk > 0 ? cents(size * risk / 100) : null,
    perDay: ok && day !== null && day > 0 ? cents(size * day / 100) : null,
  };
}

/**
 * The read that asks whether the broker's minimum order size would risk more
 * than the chosen percentage. Null until there is something to ask: an
 * instrument, a timeframe and a risk that is a usable number.
 */
export function minLotPath(c: Pick<TradeChoice, "symbol" | "timeframe" | "riskPercent">): string | null {
  const risk = num(c.riskPercent);
  if (!c.symbol || !c.timeframe || risk === null || risk <= 0 || risk > 100) return null;
  const q = new URLSearchParams({
    symbol: c.symbol, timeframe: c.timeframe, riskPercent: String(risk),
  });
  return `trade/min-lot?${q.toString()}`;
}

const usd = (n: number) => `$${n.toFixed(2)}`;

/**
 * The warning shown under Risk, or null when there is nothing to warn about.
 *
 * It is shown only when the server says the minimum size exceeds the chosen
 * risk, and it says so as an estimate. A read that did not answer produces a
 * quiet "could not check" and never a reassurance: silence would read as
 * "this is fine", which is a claim nobody made.
 */
export function minLotNotice(
  r: MinLotRead | null | undefined,
  asked?: Pick<TradeChoice, "symbol" | "timeframe" | "riskPercent">,
): { tone: "warn" | "muted"; text: string } | null {
  if (!r) return null;
  if (r.status === "unavailable") {
    return { tone: "muted", text: "Could not check the broker's minimum size right now." };
  }
  const m = r.minLot;
  if (r.status !== "ok" || !m || !m.exceeds) return null;
  // An answer for a different instrument, timeframe or risk than is chosen now
  // is a stale one: the choice changed while it was on its way. Showing it
  // would warn about something the client is no longer looking at.
  if (asked) {
    const want = num(asked.riskPercent);
    // The server rounds the percentage to two places.
    if (m.symbol !== asked.symbol || m.timeframe !== asked.timeframe
        || want === null || Math.abs(m.targetPct - want) > 0.006) return null;
  }
  return {
    tone: "warn",
    text:
      `The broker's smallest order for ${m.symbol} is ${m.minUnits} ${m.unitLabel}` +
      (m.lots !== null ? ` (${m.lots} lot)` : "") + `. ` +
      `With a typical stop (${m.basis}) that risks about ${usd(m.riskUsd)} ` +
      `(${m.riskPct}% of the account), more than the ${usd(m.targetUsd)} ` +
      `(${m.targetPct}%) you chose. An estimate: a rule with its own stop will differ. ` +
      `The trade is still sized at the minimum, and the day's loss limit counts what is left.`,
  };
}

/**
 * A stop that sits inside one typical candle, or null when it does not.
 *
 * The wizard starts every instrument at 20 pips, whatever it is. On gold that
 * is $2 against hourly candles of about $14, and a stop that small is reached
 * by ordinary movement before the setup can play out: a demo account took
 * eight stop-outs in a row on a $3 stop. This says so, as an observation about
 * the market's size and not a claim about results, and offers a wider stop. It
 * never blocks: the client's number stays theirs.
 */
export function stopNotice(
  r: MinLotRead | null | undefined,
  c: Pick<TradeChoice, "symbol" | "timeframe" | "stopLossPips">,
): { text: string; suggestPips: number } | null {
  if (!r || r.status !== "ok" || !r.minLot) return null;
  const m = r.minLot;
  const atr = m.atrPips;
  if (typeof atr !== "number" || !(atr > 0)) return null;
  // An answer for another instrument or timeframe is stale: the choice moved
  // while it was on its way.
  if (m.symbol !== c.symbol || m.timeframe !== c.timeframe) return null;
  const stop = num(c.stopLossPips);
  if (stop === null || stop <= 0 || stop >= atr) return null;
  const suggestPips = Math.min(500, Math.max(1, Math.round(2.5 * atr)));
  return {
    suggestPips,
    text:
      `Your ${stop}-pip stop is ${(stop / atr).toFixed(1)}\u00d7 one typical ` +
      `${m.timeframe} candle for ${m.symbol} (about ${atr} pips). A stop smaller ` +
      `than a candle is usually reached by ordinary price movement, not because ` +
      `the setup was wrong. It is your choice; a wider stop means fewer, ` +
      `smaller positions for the same risk.`,
  };
}

/**
 * The read for the Review step's risk preview — the server's own number,
 * sized against the account's REAL balance, unlike `riskAmounts()` above
 * (which only has whatever the client typed into `accountSize`). Null
 * until there is a real account chosen: the server needs to know which
 * one's balance to read, and demo/live are priced differently.
 */
export function riskPreviewPath(
  c: Pick<TradeChoice, "symbol" | "timeframe" | "account" | "riskPercent"
    | "dailyLossPercent" | "maxOpenPositions" | "stopLossPips" | "capitalAllocated">,
  stopSource: StopSource,
): string | null {
  const risk = num(c.riskPercent);
  const day = num(c.dailyLossPercent);
  const positions = num(c.maxOpenPositions);
  if (!c.symbol || !c.timeframe || (c.account !== "demo" && c.account !== "live")
      || risk === null || risk <= 0 || day === null || day <= 0
      || positions === null || positions <= 0) return null;
  const q = new URLSearchParams({
    symbols: c.symbol, timeframe: c.timeframe, account: c.account,
    riskPercent: String(risk), maxDailyLossPercent: String(day),
    maxOpenPositions: String(Math.trunc(positions)), stopSource,
  });
  if (stopSource === "client") {
    const stop = num(c.stopLossPips);
    if (stop === null || stop <= 0) return null;
    q.set("stopLossPips", String(stop));
  }
  // Caps the sizing basis at min(capitalAllocated, balance) server-side —
  // omitted (not sent as 0 or empty) when the client hasn't typed one, so
  // the preview still sizes against the whole balance exactly as before.
  const capital = num(c.capitalAllocated);
  if (capital !== null && capital > 0) q.set("capitalAllocated", String(capital));
  return `automation/setup/risk-preview?${q.toString()}`;
}

/**
 * The Review step's risk-preview panel, or null when there is nothing
 * usable to show yet (not connected, a stale answer, or an unreadable
 * balance). Deliberately returns plain data, not JSX, so it stays testable
 * without a DOM.
 */
export function riskPreviewView(
  r: RiskPreviewRead | null | undefined,
  asked?: Pick<TradeChoice, "symbol" | "timeframe" | "account">,
): { lines: string[]; note: string; warn: boolean } | null {
  if (!r || r.status !== "ok" || !("riskPreview" in r) || !r.riskPreview) return null;
  const p = r.riskPreview;
  // Stale answer: the choice moved on while this was in flight.
  if (asked && (p.symbol !== asked.symbol || p.timeframe !== asked.timeframe
      || p.account !== asked.account)) return null;
  // Capital allocated caps the sizing basis below the real balance: say so,
  // rather than naming "balance" for a percentage that was never taken of
  // the whole account.
  const capped = p.capitalAllocated !== null && p.sizingBasis < p.balance;
  const ofWhat = capped ? `of the ${usd(p.sizingBasis)} allocated` : "of balance";
  const lines = [
    `Per trade: about ${usd(p.riskPerTradeUsd)}` +
      (p.riskPerTradePct !== null ? ` (${p.riskPerTradePct}% ${ofWhat})` : ""),
    `Size: ${p.units} ${p.unitLabel}` +
      (p.lots !== null ? ` (${p.lots} lot)` : "") +
      (p.minLotExceedsTarget
        ? ` — the broker's minimum order size for this instrument` : ""),
    `If every allowed position (${p.maxOpenPositions}) were sized the same: ` +
      `up to ${usd(p.worstCaseExposureUsd)}` +
      (p.worstCaseExposurePct !== null ? ` (${p.worstCaseExposurePct}%)` : ""),
    `Day's loss limit: ${usd(p.maxDailyLossUsd)} (${p.maxDailyLossPct}% ${ofWhat})`,
  ];
  return {
    lines, note: p.note,
    warn: p.minLotExceedsTarget || p.worstCaseExceedsDailyCap,
  };
}

/** The input maxima of the stop and target fields. */
export const STOP_MAX_PIPS = 500;
export const TARGET_MAX_PIPS = 2000;
/** The default stop is this many typical candles; the target is twice the stop. */
export const DEFAULT_STOP_CANDLES = 2.5;
/**
 * The server's own floor for a default (not client-chosen) stop \u2014
 * automation_setup.STOP_FLOOR_PIPS. A default below this is refused outright
 * (SETUP_INVALID) rather than silently widened, so the wizard must never
 * offer one: on a calm pair/timeframe the candle-based number can come out
 * under 20, and that used to reach Review as a default the server would
 * then reject.
 */
export const MIN_DEFAULT_STOP_PIPS = 20;

/**
 * The stop and target the wizard prefills for the chosen instrument and
 * timeframe, from the candle size the min-lot read already returns, or null
 * when there is no usable reading for exactly this choice.
 *
 * Every instrument used to start at 20 pips / 40 pips. On gold that is $2
 * against hourly candles of about $14, so the starting point was inside the
 * market's noise for the one client who never touched it. This is a starting
 * point and nothing more: the page applies it only while neither field has
 * been edited, and it never offers a default narrower than the server's own
 * floor (MIN_DEFAULT_STOP_PIPS) \u2014 the server does not widen a default stop,
 * it refuses it. The numbers come from candle size, not from any result, and
 * the note says so.
 */
export function atrDefaults(
  r: MinLotRead | null | undefined,
  c: Pick<TradeChoice, "symbol" | "timeframe">,
): { stop: number; target: number; atrPips: number; capped: boolean; text: string } | null {
  if (!r || r.status !== "ok" || !r.minLot) return null;
  const m = r.minLot;
  const atr = m.atrPips;
  if (typeof atr !== "number" || !(atr > 0)) return null;
  if (m.symbol !== c.symbol || m.timeframe !== c.timeframe) return null;
  const raw = Math.max(1, Math.round(DEFAULT_STOP_CANDLES * atr));
  const stop = Math.min(STOP_MAX_PIPS, Math.max(MIN_DEFAULT_STOP_PIPS, raw));
  const target = Math.min(TARGET_MAX_PIPS, stop * 2);
  const capped = raw > STOP_MAX_PIPS;
  const floored = raw < MIN_DEFAULT_STOP_PIPS;
  return {
    stop, target, atrPips: atr, capped,
    text:
      `Starting numbers for ${m.symbol} on ${m.timeframe}: one typical candle is ` +
      `about ${atr} pips, so the stop starts at ${DEFAULT_STOP_CANDLES}\u00d7 that ` +
      `(${stop} pips${capped ? `, the most the field allows`
        : floored ? `, the least a default stop may be` : ""}) and the target ` +
      `at twice the stop (${target} pips). They come from candle size, not from ` +
      `any result. Change either box and the numbers are yours.`,
  };
}

/** What is still to choose, in the order the page asks for it. Empty = ready. */
export function missingChoices(c: TradeChoice): string[] {
  const out: string[] = [];
  if (!c.symbol) out.push("an instrument");
  if (!c.strategy && !c.custom) out.push("a strategy or a method of your own");
  const capital = num(c.capitalAllocated);
  if (capital === null || capital < 1) out.push("capital to allocate");
  const risk = num(c.riskPercent);
  if (risk === null || risk <= 0 || risk > 100) out.push("a risk per trade");
  const day = num(c.dailyLossPercent);
  if (day === null || day <= 0 || day > DAILY_LOSS_CEILING) {
    out.push("a valid daily loss limit");
  }
  const positions = num(c.maxOpenPositions);
  if (positions === null || positions < 1 || positions > 8
      || !Number.isInteger(positions)) {
    out.push("a position limit");
  }
  const stop = num(c.stopLossPips);
  if (stop === null || stop < 1 || stop > 500) out.push("a stop loss");
  const target = num(c.takeProfitPips);
  if (target === null || target < 1 || target > 2000) out.push("a take profit");
  if (!c.level) out.push("who acts on a setup");
  return out;
}

/** Why Continue is disabled on a wizard step, or null when the step is done. */
export function stepBlock(step: number, c: TradeChoice): string | null {
  if (step <= 0 && !c.symbol) return "Choose an instrument.";
  if (step === 1 && !c.strategy && !c.custom) return "Choose a strategy.";
  if (step === 2) {
    const miss = missingChoices(c).filter(
      (m) => m !== "an instrument" && m !== "a strategy or a method of your own",
    );
    if (miss.length) return `Still to choose: ${miss.join(", ")}.`;
  }
  if (step === 3 && c.account !== "demo" && c.account !== "live") {
    return "Choose demo or live.";
  }
  return null;
}

export type SetupPayload = {
  symbols: string[];
  timeframe: string;
  strategy?: string;
  sourceRuleId?: string;
  capitalAllocated: number;
  riskPercent: number;
  maxDailyLossPercent: number;
  maxOpenPositions: number;
  stopLossPips: number;
  takeProfitPips: number;
  automationLevel: string;
  account: "demo" | "live";
  /** Whether the stop is the wizard's own default or one the client chose. The
   *  server holds only a default to the spread-and-noise floor. */
  stopSource?: StopSource;
};

export type StopSource = "default" | "client";

/**
 * The one body POST /automation/setup accepts. The server rebuilds the rule
 * from it and is the check that matters; this only sends a body it will accept.
 */
export function setupPayload(
  c: TradeChoice,
  opts: { stopSource?: StopSource } = {},
): SetupPayload {
  if (!c.symbol || (!c.strategy && !c.custom)) {
    throw new Error("a strategy or method is required");
  }
  if (c.account !== "demo" && c.account !== "live") {
    throw new Error("an account is required");
  }
  const risk = num(c.riskPercent);
  const day = num(c.dailyLossPercent);
  const capital = num(c.capitalAllocated);
  const positions = num(c.maxOpenPositions);
  const stop = num(c.stopLossPips);
  const target = num(c.takeProfitPips);
  if (risk === null || day === null || capital === null || positions === null
      || stop === null || target === null) {
    throw new Error("the risk settings are incomplete");
  }
  const symbols = [c.symbol, ...c.also.filter((s) => s && s !== c.symbol)];
  const shared = {
    symbols,
    timeframe: c.timeframe,
    capitalAllocated: capital,
    riskPercent: risk,
    maxDailyLossPercent: day,
    maxOpenPositions: Math.trunc(positions),
    stopLossPips: stop,
    takeProfitPips: target,
    automationLevel: c.level,
    account: c.account,
  };
  const withSource = opts.stopSource ? { ...shared, stopSource: opts.stopSource } : shared;
  if (c.strategy) return { ...withSource, strategy: c.strategy.id };
  return { ...withSource, sourceRuleId: c.custom!.ruleDocId };
}

/**
 * What the review step's button is, given the account the client picked.
 *
 * Demo uses a connected demo account. Live uses `startState` only once a live
 * account is the selected one — `canAutomate` on a demo selection is not
 * permission to trade live. Otherwise the button is the request or the wait,
 * and it does not start.
 */
export function accountAction(
  intent: TradeChoice["account"],
  input: { status: CtraderStatus | null; execution: Execution | null; mt5?: Mt5Status | null },
): StartState {
  // MT5, when it's this user's active broker, is checked FIRST and
  // exclusively — never cTrader's account list. A client whose rule and
  // every order go through MT5 must never be told to "Connect cTrader" (or
  // shown a stale cTrader account number) just because this wizard asked
  // the wrong broker's status. Live is not reachable here: MT5 has no
  // live-activation path on this deployment (`mt5_link.activate` only ever
  // verifies DEMO). Refuse a stale live selection before looking at
  // any linked cTrader account.
  if (input.mt5?.isCurrentBroker && intent === "live") {
    return { kind: "live_closed", label: "MT5 demo only", href: "/connect/mt5",
             reason: "MT5 automation requires an active demo account." };
  }
  if (input.mt5?.isCurrentBroker && intent === "demo") {
    if (!input.mt5.connected) {
      return { kind: "live_closed", label: "EA offline", href: "/connect/mt5",
               reason: "MT5 is your active broker, but the EA bridge hasn't "
                 + "synced recently. Make sure MetaTrader is running with "
                 + "Algo Trading enabled, then come back here." };
    }
    if (input.mt5.mode !== "demo") {
      return { kind: "live_closed", label: "Verify MT5 demo", href: "/connect/mt5",
               reason: "The EA must report a verified demo account." };
    }
    return { kind: "demo", label: "Start on demo", reason: null, accountId: "mt5" };
  }
  if (intent === "demo") {
    const demo = input.status?.accounts?.find((a) => a.mode === "demo");
    if (!input.status?.connected || !demo) {
      return { kind: "connect", label: "Connect cTrader",
               reason: "Connect a demo account to run this." };
    }
    return { kind: "demo", label: "Start on demo", reason: null,
             accountId: String(demo.ctid) };
  }
  if (intent === "live") {
    if (input.status?.selected?.mode === "live") return startState(input);
    const gate = input.execution?.liveGate;
    if (gate?.request?.status === "pending") {
      return { kind: "live_closed", label: "Awaiting approval", href: "/live",
               reason: "Your request for live access is waiting for approval." };
    }
    if (gate?.status === "unknown") {
      return { kind: "live_closed", label: "Live status unknown", href: "/live",
               reason: gate.summary
                 || "The live status could not be read, so nothing starts." };
    }
    return { kind: "live_closed", label: "Request live access", href: "/live",
             reason: gate?.summary
               || input.execution?.message
               || "Live access is not open on this account yet." };
  }
  return { kind: "choose_account", label: "Choose an account",
           reason: "Pick demo or live." };
}

/**
 * The document the server is sent. Starts from the rule builder's own BLANK
 * so a field this page does not ask about is the same default the builder
 * would have written, and then writes the choices over it. The strategy
 * decides entries and exits, so the conditions are emptied (`presetRuleBody`).
 */
export function tradeBody(c: TradeChoice): Partial<RuleDoc> {
  if (!c.strategy && !c.custom) throw new Error("a strategy or method is required");
  const draft = {
    ...BLANK,
    name: `${c.strategy ? c.strategy.label : c.custom!.name} · ${c.symbol}`,
    symbols: c.symbol,
    timeframe: c.timeframe,
    automationLevel: c.level,
    sizingMode: "risk_percent",
    riskPercent: c.riskPercent.trim(),
    maxDailyLossPercent: c.dailyLossPercent.trim(),
  };
  if (c.strategy) return presetRuleBody(toDoc(draft), c.strategy.id);
  // The client's own method: its entry and exit conditions and the sides it
  // trades, written over the shared terms. No `strategy` field, so the rule
  // runs from the conditions exactly as the builder's own rules do.
  const m = c.custom!;
  return {
    ...toDoc(draft),
    sides: m.sides,
    entry: m.entry,
    exit: m.exit,
  } as Partial<RuleDoc>;
}

export type StartState =
  | { kind: "connect"; label: string; reason: string }
  | { kind: "choose_account"; label: string; reason: string }
  | { kind: "demo"; label: string; reason: null; accountId: string }
  | { kind: "live"; label: string; reason: null; accountId: string }
  | { kind: "live_closed"; label: string; reason: string; href: string };

/**
 * What the Start button is allowed to be, from the server's answers alone.
 *
 * Demo starts. Live starts only when the SERVER says this client can automate
 * on it; otherwise the button becomes the next step towards live (request
 * access, or waiting for approval) and starts nothing. The browser never
 * decides that a live account is usable.
 */
export function startState(input: {
  status: CtraderStatus | null;
  execution: Execution | null;
}): StartState {
  const { status, execution } = input;
  if (!status || !status.connected || status.accounts.length === 0) {
    return { kind: "connect", label: "Connect cTrader",
             reason: "Connect a cTrader account to run a strategy on it." };
  }
  const sel = status.selected;
  if (!sel) {
    return { kind: "choose_account", label: "Choose an account",
             reason: "Pick the account this should run on." };
  }
  const id = String(sel.ctid);
  const demo = status.accounts.find((a) => a.mode === "demo");
  // Live execution closed: a linked demo account stays the thing that can
  // start. The live account is still readable; it is not a start target.
  if (sel.mode === "live" && !execution?.canAutomate && demo) {
    return { kind: "demo", label: "Start on demo", reason: null, accountId: String(demo.ctid) };
  }
  if (sel.mode === "demo") {
    return { kind: "demo", label: "Start on demo", reason: null, accountId: id };
  }
  if (execution?.canAutomate) {
    return { kind: "live", label: "Start on live", reason: null, accountId: id };
  }
  const req = execution?.liveGate?.request?.status;
  if (req === "pending") {
    return { kind: "live_closed", label: "Awaiting approval", href: "/live",
             reason: "Your request for live access is waiting for approval." };
  }
  if (execution?.liveGate?.status === "unknown") {
    return { kind: "live_closed", label: "Live status unknown", href: "/live",
             reason: execution.liveGate.summary
               || "The live status could not be read, so nothing starts." };
  }
  return { kind: "live_closed", label: "Request live access", href: "/live",
           reason: execution?.liveGate?.summary
             || execution?.message
             || "Live access is not open on this account yet." };
}
