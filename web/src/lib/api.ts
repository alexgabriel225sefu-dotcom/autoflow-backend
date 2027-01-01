/**
 * The one way this app talks to the Apex4Traders backend.
 *
 * WHY THE RESULT IS A DISCRIMINATED UNION
 *
 * Every call returns either {ok: true, data} or {ok: false, status, code,
 * message}. TypeScript then refuses to let a component read `data` without
 * first proving the call succeeded, which is the whole point: the failure
 * this shape prevents is a screen that renders a confident empty state over a
 * request that actually returned 503. "No open positions" and "we could not
 * reach your broker" look identical if the error path is allowed to fall
 * through to the success path, and only one of them is safe to believe.
 *
 * The backend already answers in this spirit — reads carry {connected,
 * status} and omit their data key unless status is "ok" — so the client's job
 * is to preserve that distinction, never to smooth it over.
 */
import { createClient } from "./supabase/client";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") ?? "";

export type ApiError = {
  ok: false;
  status: number;
  code: string;
  message: string;
  problems?: string[];
  licenceState?: string;
  capability?: string;
  /** Present on RATE_LIMITED, so a retry can wait rather than hammer. */
  retryAfterSec?: number;
  /**
   * When the read that got this RATE_LIMITED answer will ask again by itself,
   * as a clock time in milliseconds. Set by `useRead`, never by the server,
   * and only when the retry is really scheduled, so a screen may count down
   * to it ("Busy, retrying in N s") without promising something that will
   * not happen.
   */
  retryAt?: number;
  /**
   * A keyed reference to one broker-link attempt, safe to display and to
   * quote. It identifies the attempt in the server logs and reveals neither
   * the nonce it derives from nor who made it — which is the point: the
   * alternative was asking people to photograph a screen that has their
   * session on it.
   */
  diagnosticId?: string;
  /**
   * Where to open a broker account under the referral programme, present ONLY
   * on an ACCOUNT_LIMIT refusal — the moment a client has just tried to add
   * another real-money account and is the one client actually asking.
   *
   * The url and the disclosure arrive TOGETHER and must be rendered together.
   * The server has no accessor that returns the url alone, for the same
   * reason: the arrangement pays the operator from the volume the client
   * trades, and a link shown without saying so is the version both a client
   * and a regulator object to.
   */
  brokerSignup?: { url: string; disclosure: string };
};

export type ApiResult<T> = { ok: true; data: T } | ApiError;

/** Codes the UI branches on rather than matching against English text. */
export const CODES = {
  AUTH_REQUIRED: "AUTH_REQUIRED",
  AUTH_UNAVAILABLE: "AUTH_UNAVAILABLE",
  /** The platform could not reach its store. Never means "you have none". */
  STORE_UNAVAILABLE: "STORE_UNAVAILABLE",
  LICENCE_REQUIRED: "LICENCE_REQUIRED",
  NOT_FOUND: "NOT_FOUND",
  UNSUPPORTED: "UNSUPPORTED",
  RULE_INVALID: "RULE_INVALID",
  INSUFFICIENT_DATA: "INSUFFICIENT_DATA",
  RATE_LIMITED: "RATE_LIMITED",
  NETWORK: "NETWORK",
} as const;

function fail(status: number, code: string, message: string, extra = {}): ApiError {
  return { ok: false, status, code, message, ...extra };
}

/**
 * Both halves or neither. A payload carrying a url and no disclosure is
 * dropped rather than rendered — the server does not produce one, so if it
 * ever arrives something is wrong, and showing a bare referral link is the
 * one outcome worth refusing.
 */
function isBrokerSignup(v: unknown): v is { url: string; disclosure: string } {
  if (typeof v !== "object" || v === null) return false;
  const o = v as Record<string, unknown>;
  return typeof o.url === "string" && o.url.startsWith("https://")
    && typeof o.disclosure === "string" && o.disclosure.length > 0;
}

/**
 * The Supabase access token for the current session, or null.
 *
 * Read fresh on every call rather than cached in a module variable: a token
 * that refreshed in another tab must be the one we send, and a stale one
 * would log the client out of a session that is perfectly alive.
 */
/** How long the session lookup may take before it is reported, not awaited. */
export const SESSION_TIMEOUT_MS = 8_000;
/** How long one API request may take. Reads on a phone moving between WiFi and
 *  mobile data can otherwise hang with nothing to show but a skeleton. */
export const REQUEST_TIMEOUT_MS = 25_000;

const TIMED_OUT = Symbol("timed out");

/** How long to wait before asking for the session a second time. */
export const SESSION_RETRY_MS = 350;

/**
 * The access token, asked for up to three ways.
 *
 * A session that was set a moment ago (the page a confirmation link lands on,
 * a refresh finishing in another tab) can be missing from the first read and
 * present in the second. Reporting "sign in again" for that instant was seen
 * on a phone right after confirming an email: the page had loaded, the
 * session was real, and every card said AUTH_REQUIRED. So a missing session
 * is read once more after a short wait, and then a refresh is tried, before
 * it is given up as signed out.
 */
async function sessionToken(): Promise<string | null> {
  const supabase = createClient();
  const read = async () => (await supabase.auth.getSession()).data.session?.access_token ?? null;
  const first = await read();
  if (first) return first;
  await new Promise((resolve) => setTimeout(resolve, SESSION_RETRY_MS));
  const second = await read();
  if (second) return second;
  try {
    const { data } = await supabase.auth.refreshSession();
    return data.session?.access_token ?? null;
  } catch {
    return null;
  }
}

async function bearer(): Promise<string | null | typeof TIMED_OUT> {
  // THE SESSION LOOKUP HAS A DEADLINE. `getSession` can wait on a storage lock
  // held by another tab, or on a token refresh over a connection that has
  // just changed. With no deadline the read never resolved, and an
  // authenticated page stayed a skeleton for ever — seen on a phone, where
  // "Account · Loading" never gave way to the selected demo account. A
  // deadline turns that into an answer the page can show and retry.
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const lookup = sessionToken();
    const deadline = new Promise<typeof TIMED_OUT>((resolve) => {
      timer = setTimeout(() => resolve(TIMED_OUT), SESSION_TIMEOUT_MS);
    });
    return await Promise.race([lookup, deadline]);
  } catch {
    return null;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/**
 * A GET that carries no session, for the routes that need none.
 *
 * There are three of those on the API and only one a browser reads:
 * billing/offer, which a visitor on the pricing page has no session for. It
 * goes through the same response handling as `api`, so a failure arrives as
 * the same ApiError and no screen has to invent a second way to be unsure.
 *
 * Deliberately GET-only and deliberately separate, so "no token" stays a
 * decision made per call site rather than a fallback inside `api` that an
 * authenticated route could reach by accident.
 */
export async function publicApi<T>(
  path: string,
  init: { signal?: AbortSignal } = {},
): Promise<ApiResult<T>> {
  return request<T>(path, { signal: init.signal }, null);
}

export async function api<T>(
  path: string,
  init: {
    method?: string; body?: unknown; signal?: AbortSignal;
    /** For the few requests whose work legitimately takes longer than a read: a
     *  close waits on the broker. Default REQUEST_TIMEOUT_MS. */
    timeoutMs?: number;
    /** What to say if it does time out, when "check your connection" would be
     *  wrong — the server may still be doing the work. */
    timeoutMessage?: string;
  } = {},
): Promise<ApiResult<T>> {
  const token = await bearer();
  if (token === TIMED_OUT) {
    return fail(0, CODES.AUTH_UNAVAILABLE,
      "Your session could not be confirmed in time. Check your connection and try again.");
  }
  if (!token) {
    return fail(401, CODES.AUTH_REQUIRED, "Sign in to continue.");
  }
  return request<T>(path, init, token);
}

async function request<T>(
  path: string,
  init: {
    method?: string; body?: unknown; signal?: AbortSignal;
    timeoutMs?: number; timeoutMessage?: string;
  },
  token: string | null,
): Promise<ApiResult<T>> {
  let res: Response;
  // One signal for "the caller gave up" and "this took too long", so a hung
  // request ends as an error the page can show instead of as nothing.
  const ctl = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; ctl.abort(); }, init.timeoutMs ?? REQUEST_TIMEOUT_MS);
  const onCallerAbort = () => ctl.abort();
  if (init.signal) {
    if (init.signal.aborted) ctl.abort();
    else init.signal.addEventListener("abort", onCallerAbort, { once: true });
  }
  try {
    res = await fetch(`${API_BASE}/api/v1/${path.replace(/^\//, "")}`, {
      method: init.method ?? "GET",
      signal: ctl.signal,
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(init.body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
      cache: "no-store",
    });
  } catch (e) {
    // A network failure is NOT an empty result. Reported as its own code so
    // no screen can mistake it for "you have nothing".
    if (timedOut) {
      return fail(0, CODES.NETWORK,
        init.timeoutMessage
          ?? "The request took too long. Check your connection and try again.");
    }
    return fail(0, CODES.NETWORK, e instanceof Error ? e.message : "Network error");
  } finally {
    clearTimeout(timer);
    init.signal?.removeEventListener("abort", onCallerAbort);
  }

  let payload: Record<string, unknown> = {};
  try {
    payload = (await res.json()) as Record<string, unknown>;
  } catch {
    if (!res.ok) return fail(res.status, "BAD_RESPONSE", `Server error (${res.status}).`);
  }

  if (!res.ok || payload.ok === false) {
    const err = (payload.error ?? {}) as Record<string, unknown>;
    return fail(
      res.status,
      String(err.code ?? "ERROR"),
      String(err.message ?? `Request failed (${res.status}).`),
      {
        problems: Array.isArray(err.problems) ? (err.problems as string[]) : undefined,
        licenceState: err.licenceState as string | undefined,
        capability: err.capability as string | undefined,
        retryAfterSec: typeof err.retryAfterSec === "number" ? err.retryAfterSec : undefined,
        diagnosticId: typeof err.diagnosticId === "string" ? err.diagnosticId : undefined,
        brokerSignup: isBrokerSignup(err.brokerSignup) ? err.brokerSignup : undefined,
      },
    );
  }
  return { ok: true, data: payload as T };
}

/* ── the shapes the backend actually returns ─────────────────────────── */

export type Licence = {
  state: "none" | "active" | "expired" | "revoked";
  expiresAt: number | null;
  plan: string | null;
};
/**
 * What this release charges for, for pages with no session to ask.
 *
 * A signed-in client gets this from the server, in `me.execution.planNotice`
 * — that is the copy of record. The landing and sign-up pages have no session
 * and cannot ask, so they use this constant, and content.test.ts pins it to
 * the Python that produces the other one. Two places is one more than ideal;
 * a visitor not being told whether signing up costs money is worse.
 */
export const PLAN_NOTICE =
  "Demo accounts are free for a 14-day trial. Real-money account access is " +
  "a paid plan, and live execution is not enabled in this release.";

/**
 * What the SERVER says this client may do. Not derived here.
 *
 * Reading a licence state and an account mode and combining them into a
 * verdict is a decision, and it is made once, in
 * apex/platform/entitlement.py. A second copy of that decision in the browser
 * would be a copy that can disagree — and the disagreement people notice is
 * the one where the UI offers a control the server then refuses.
 */
export type Execution = {
  accountMode: "demo" | "live" | "unknown";
  entitlement: "free_demo" | "paid_live";
  licenceState: Licence["state"];
  /** False in this release, from the server, every time. */
  liveExecutionEnabled: boolean;
  planNotice: string;
  canAutomate: boolean;
  /**
   * Whether this client may freeze a rule version. NOT the same permission as
   * canAutomate, and not derivable from the licence state by a component:
   * activation records terms, it does not trade, and the free tier is allowed
   * it. The rule page decided this for itself once and dead-ended every free
   * demo client — they could build a rule and never activate it.
   */
  canActivate: boolean;
  /** Why not, when canActivate is false. The server's words. */
  activationRefusal: string | null;
  /**
   * The plan on file: the free trial, the paid one, or none. The server
   * decides what these mean — `entitlement` is the answer to "has this client
   * paid for live", and it is NOT derivable from `plan` by a component.
   */
  plan: string;
  onTrial: boolean;
  /** Days remaining on the free trial, rounded up, or null when not on one. */
  trialDaysLeft: number | null;
  trialExpiresAt: number | null;
  /**
   * How many distinct real-money accounts this client may trade here. Demo
   * accounts are not limited. More than one requires their broker account to
   * be confirmed under the referral programme, which only the operator can
   * record — so a component must never offer to raise this itself.
   */
  accountAllowance: number;
  reason:
    | null
    | "NOT_CONNECTED"
    | "REAUTH_REQUIRED"
    | "LIVE_NOT_AVAILABLE"
    | "LIVE_GATE_CLOSED"
    | "LIVE_GATE_UNKNOWN"
    | "LICENCE_REVOKED"
    /** The free trial ran out. Different next step from NO_LICENCE. */
    | "TRIAL_EXPIRED"
    /** No trial on file at all — never started, or cleared. */
    | "NO_LICENCE"
    /**
     * Live IS open on this deployment, and this client's plan does not cover
     * it. Deliberately distinct from LIVE_NOT_AVAILABLE, which means nobody
     * can trade live here yet: the two have different next steps, and telling
     * a paying client the wrong one is a lie about what they bought.
     */
    | "LIVE_NOT_ENTITLED";
  message: string;
  /**
   * "LIVE" is real money. It is its own word rather than the ABSENCE of
   * "LIVE BLOCKED" — a client must never have to infer that they are trading
   * real money from a badge that stopped appearing.
   */
  badge: "DEMO" | "LIVE" | "LIVE BLOCKED" | "NOT CONNECTED" | "REAUTH REQUIRED";
  /**
   * The hard gate. Missing means the server did not say the gate is open,
   * which a screen treats as closed. The browser does not recompute it.
   */
  liveGate?: LiveGateVerdict;
};

export type LiveCondition = {
  code: string;
  status: "ok" | "missing" | "unknown";
  detail: string;
};

export type LiveGateVerdict = {
  open: boolean;
  status: "open" | "closed" | "unknown";
  summary: string;
  conditions: LiveCondition[];
  missing: LiveCondition[];
  request: { status: string; reason?: string };
  checkoutOpen: boolean;
};

export type Me = {
  user: { userId: string; email: string | null; emailVerified: boolean };
  licence: Licence;
  execution: Execution;
  operator?: boolean;
};

/**
 * The withdrawal-waiver record. `confirmation` is the receipt text the
 * server stored: the statement, the account, the time and the policy version.
 */
export type PurchaseConfirmation = {
  recorded: boolean;
  userId?: string;
  policyVersion?: string;
  consentedAt?: number;
  statement?: string;
  accessGrantedAt?: number | null;
  confirmation?: string;
};

export type CtAccount = { ctid: number | string; mode: "demo" | "live"; label?: string };
export type CtraderStatus = {
  connected: boolean;
  needsReconnect?: boolean;
  reconnectReason?: string | null;
  accounts: CtAccount[];
  selected: { ctid: number | string; mode: "demo" | "live" } | null;
  liveAllowed: boolean;
  connectedAt?: number;
  expiresAt?: number | null;
  /**
   * How many real-money accounts this client may trade here, and where more
   * come from. Carried on the ACCOUNTS read only — that is the screen where
   * "how do I add another" is a question somebody is actually asking.
   *
   * `signup` arrives with its disclosure and never without it: the server has
   * no accessor returning the url alone, because the arrangement pays the
   * operator from the volume the client trades and a link shown without
   * saying so is the version both a client and a regulator object to.
   */
  accountPlan?: {
    realMoneyAllowance: number;
    realMoneyUsed: number;
    demoUnlimited: boolean;
    confirmed: boolean;
    signup: { url: string; disclosure: string } | null;
  };
};

/**
 * What `mt5/status` reports — flat, matching `mt5_link.public_status`'s own
 * shape exactly (the route spreads it into the response body directly, not
 * nested under a key, unlike `mt5/connect`/`mt5/activate` below).
 *
 * `mode` is the EA's own reported account type, never guessed: `null` until
 * a 2.10+ EA has synced at least once. `"contest"` exists on the wire
 * (see apex/brokers/mt5_bridge.py's _MODE_MAP) but this platform has no
 * contest-specific UI for it — it is treated exactly like an unverified
 * mode here (not demo, not safe to activate), the same fail-closed reading
 * `gates._platform_mode` already gives it server-side.
 */
export type Mt5Status = {
  lastSyncAt?: number | null;
  eaVersion?: string | null;
  expectedEaVersion?: string;
  /** Why no new trade may open (outdated EA, broker time zone not confirmed),
   *  or null. Closing and changing stops still work. */
  openBlockReason?: string | null;
  needsReconciliation?: boolean;
  accountMismatch?: boolean;
  status: string;
  provider: "mt5";
  linked: boolean;
  connected: boolean;
  lastSyncAgoSec: number | null;
  mode: "demo" | "live" | "contest" | null;
  isCurrentBroker: boolean;
  canActivate: boolean;
  /** The EA chart's own timeframe in minutes (its TIMEFRAME input), not the
   *  strategy's chosen one. Null before any sync has reported it. A
   *  mismatch against the chosen strategy's timeframe is refused outright
   *  by MT5Broker.get_candles, so this is for warning before that happens. */
  eaTimeframeMinutes: number | null;
  /** The active binding's login/server once isCurrentBroker is true,
   *  otherwise the EA's current live sync (for Connect MT5's own preview
   *  before activating). Null when neither is known yet. */
  login: string | number | null;
  server: string | null;
};

/**
 * The offer, as the SERVER states it. Never assembled in the browser.
 *
 * `priceMinor` is in the currency's minor unit, which is what the payment
 * provider works in and therefore what billing.py keeps. Formatting happens
 * at the edge, in one place, so no screen rounds it differently.
 *
 * `checkoutEnabled` is both of the server's checkout gates, already combined.
 * A component must not decide this: payments are off in this release, and a
 * button that offers to take money when the server will refuse is the
 * dangerous direction to be wrong in.
 */
export type PublicOffer = {
  sku: string;
  plan: string;
  purchaseMode: string;
  priceMinor: number;
  currency: string;
  periodDays: number | null;
  checkoutEnabled: boolean;
  /**
   * Whether this build can create a checkout. Absent or false means it
   * cannot, even when checkoutEnabled is true — that flag is intent, and
   * the purchase route still answers 501.
   */
  checkoutImplemented?: boolean;
};

/** What the waitlist route answers. It never returns the address. */
export type WaitlistResult = {
  status: "added" | "already";
  /** Present on a repeat call: whether it filled in a blank. */
  answered?: boolean;
};

/**
 * Ask to be told when access opens.
 *
 * POSTs without a session, because a visitor has none. Returns the same
 * ApiResult shape as everything else, so the form has one way to be unsure.
 */
export async function joinWaitlist(
  email: string,
  source: "landing" | "pricing" | "direct",
  answers?: { platform?: string; broker?: string },
): Promise<ApiResult<WaitlistResult>> {
  return request<WaitlistResult>(
    "waitlist",
    { method: "POST", body: { email, source, ...(answers ?? {}) } },
    null);
}

/** `priceMinor` + `currency` as the reader's locale would write them. */
export function formatOfferPrice(offer: PublicOffer, locale?: string): string {
  const code = (offer.currency || "usd").toUpperCase();
  const major = (offer.priceMinor ?? 0) / 100;
  try {
    return new Intl.NumberFormat(locale, {
      style: "currency",
      currency: code,
      // A whole-number price should not read as "$499.00" on a pricing card,
      // and a price with cents must not be silently rounded away.
      minimumFractionDigits: Number.isInteger(major) ? 0 : 2,
      maximumFractionDigits: 2,
    }).format(major);
  } catch {
    // An unknown currency code must not take the page down with it.
    return `${major} ${code}`;
  }
}

/** Reads that can be "we could not ask". `status` is never assumed. */
export type ReadState = "ok" | "not_connected" | "reauth_required" | "unavailable" | "env_mismatch" | "malformed";
export type PositionsRead = {
  connected: boolean;
  status: ReadState;
  accountId?: number | string;
  mode?: "demo" | "live";
  reason?: string;
  errorCode?: string | null;
  correlationId?: string | null;
  positions?: Position[];
};
export type OrdersRead = Omit<PositionsRead, "positions"> & { orders?: Order[] };
export type DealsRead = Omit<PositionsRead, "positions"> & { deals?: ClosedTrade[] };
export type Position = {
  symbol: string; side: "BUY" | "SELL"; units: number;
  entryPrice: number | null; stopLoss: number | null; takeProfit: number | null;
  positionId: number | string;
  currentPrice?: number | null; quoteAgeSec?: number | null; quoteStale?: boolean;
  pnlPips?: number | null; pnlAccount?: number | null; pnlIsEstimate?: boolean;
  stopDistancePips?: number | null; targetDistancePips?: number | null;
  hasStop?: boolean; warning?: string; openTime?: number | null;
};
export type ClosePositionRead = {
  // QUEUED is MT5-only: there is no synchronous close RPC, only an EA sync
  // cycle, so a close is enqueued and confirmed later by the EA's own ack.
  close: { status: "FILLED" | "PARTIAL" | "ALREADY_CLOSED" | "QUEUED"; sentence: string;
    remainingVolume?: number | null; positionId?: number | string; orderId?: string };
  sentence: string;
};
export type ClosedTrade = {
  symbol: string | null; side: "BUY" | "SELL" | null; units: number | null;
  entry: number | null; exit: number | null; net: number | null;
  closedAt: number | null; positionId?: number | string;
};
export type Order = {
  orderId: number | string; symbol: string; side: "BUY" | "SELL"; units: number;
  orderType: string | null; status: string | null;
  limitPrice: number | null; stopPrice: number | null;
};

export type Candle = { open: number; high: number; low: number; close: number; time?: number };
export type CandlesRead = Omit<PositionsRead, "positions"> & {
  candles?: Candle[]; symbol?: string; timeframe?: string;
  count?: number; requested?: number;
};

export type RuleSummary = {
  ruleDocId: string; name: string; state: "draft" | "active" | "paused" | "archived";
  version: number; symbols: string[]; timeframe: string; updatedAt: number;
  /** A preset's id, or "" for a method the client built from conditions. */
  strategy?: string;
  entryConditions?: number;
  exitConditions?: number;
};

/** One instrument the client's broker lists, classified by the engine's own
 *  allowlist: tradeable now, or the reason it is not. */
export type BrokerSymbol = {
  id: string;
  class: string;
  tradeable: boolean;
  reason: string | null;
};
export type SymbolsRead = {
  connected: boolean;
  status: string;
  accountId?: string | number;
  mode?: string;
  /** Absent unless the broker answered. An absent list is not an empty one. */
  symbols?: BrokerSymbol[];
  reason?: string;
};
/**
 * What the broker's minimum order size would risk, against what was chosen.
 * An ESTIMATE: the stop is the typical one the engine places (a multiple of
 * ATR, named in `basis`), and a rule that sets its own stop will differ.
 */
export type MinLot = {
  symbol: string;
  timeframe: string;
  minUnits: number;
  unitLabel: string;
  units: number;
  /** The same size in lots (FX only — null for metals/other, where a
   *  separate lot figure would just repeat `units`). `unitLabel` always
   *  names what `units` itself is ("units"/"oz"/"unit"), never "lot" — a
   *  lot count, when there is one, is this field. */
  lots: number | null;
  stopDistance: number;
  /** One typical candle's range (ATR 14), in pips. */
  atrPips?: number;
  targetUsd: number;
  targetPct: number;
  riskUsd: number;
  riskPct: number;
  exceeds: boolean;
  basis: string;
};
export type MinLotRead = {
  connected: boolean;
  status: string;
  accountId?: string | number;
  mode?: string;
  /** Absent unless the broker answered. */
  minLot?: MinLot;
  reason?: string;
};
/** GET automation/setup/risk-preview. A read-only preview of what a Setup
 *  rule WOULD risk, sized against the account's real current balance — not
 *  a prediction of results, and never an order. `minLotSource` is "broker"
 *  when the connected broker reported its own minimum order size, or
 *  "estimate" when it could not (a known gap on some MT5 installs) and a
 *  generic class-based guess was used instead. `worstCaseExposureUsd`/`Pct`
 *  is this one trade's risk times `maxOpenPositions` — a disclosed upper
 *  bound, not a claim that many positions will stack this way. */
export type RiskPreview = {
  symbol: string; timeframe: string; account: "demo" | "live";
  balance: number;
  /** The basis sizing actually used: `balance`, or the client's own
   *  capitalAllocated when that is smaller. Equal to `balance` whenever no
   *  cap applied. */
  sizingBasis: number;
  /** Echoes the cap sizing was asked to respect, or null when none was sent
   *  (the preview then sizes against the whole balance, as it always did). */
  capitalAllocated: number | null;
  stopSource: "default" | "client"; stopLossPips: number;
  atrPips: number | null;
  units: number; unitLabel: string;
  /** Same size in lots, FX only — see MinLot.lots. */
  lots: number | null;
  minUnits: number; minLotSource: "broker" | "estimate";
  minLotExceedsTarget: boolean;
  riskPerTradeUsd: number; riskPerTradePct: number | null;
  targetRiskUsd: number; targetRiskPct: number;
  maxOpenPositions: number;
  worstCaseExposureUsd: number; worstCaseExposurePct: number | null;
  maxDailyLossUsd: number; maxDailyLossPct: number;
  worstCaseExceedsDailyCap: boolean;
  note: string;
};
export type RiskPreviewRead =
  | { connected: boolean; status: "ok"; accountId?: string | number; mode?: string; riskPreview: RiskPreview }
  | { connected: boolean; status: string; accountId?: string | number; mode?: string; reason?: string };
export type RuleDoc = RuleSummary & Record<string, unknown>;

/**
 * One of the engine's ready-made strategies, as the server describes it.
 *
 * `refuses` is the field that matters most on the screen, and it is a field
 * rather than a sentence folded into `what` for that reason: the useful half
 * of a trading strategy is the market it declines to trade, and five of
 * these decline nothing beyond "the setup is not there". A client has to be
 * able to read that before choosing.
 *
 * `label` and `version` are the strategy class's own, read from the engine's
 * registry. Nothing in this project keeps its own name for a strategy — a
 * second copy would drift the first time one is renamed.
 */
export type StrategyPreset = {
  id: string;
  label: string;
  version: string;
  family: string;
  what: string;
  decides: string;
  refuses: string;
  /** Where the description was read from, so a claim can be checked. */
  source: string;
  /** Which candles it reads. The clock timeframe is the client's. */
  timeframeNote?: string;
  /** A published backtest, or null when this release has none. */
  backtest?: { trades: number; note: string } | null;
};

/** A strategy the engine registers and this platform does not offer. */
export type WithheldStrategy = {
  id: string;
  label: string;
  reason: string;
  kind: "rule_builder" | "high_risk" | string;
};

export type StrategyCatalogue = {
  strategies: StrategyPreset[];
  withheld: WithheldStrategy[];
  /** The rule-builder strategy id, so no component writes the string itself. */
  ruleBuilderId: string;
  /** The RuleDoc field a chosen preset is written to. */
  presetField: string;
  /**
   * Registered strategies this release has no description for. Absent when
   * there are none, which is the normal case — a key that is always present
   * and almost always empty is a key the UI learns to ignore.
   */
  unclassified?: string[];
};

/** GET /automation/setup — the wizard's library, limits, and live state. */
export type SetupLibrary = {
  strategies: StrategyPreset[];
  withheld: WithheldStrategy[];
  disclaimer: string;
  tradedSymbolNote: string;
  bounds: {
    capitalAllocated: { min: number; max: number };
    riskPercentDemo: { min: number; max: number };
    riskPercentLive: { min: number; max: number };
    maxDailyLossPercent: { min: number; max: number };
    maxOpenPositions: { min: number; max: number };
    stopLossPips: { min: number; max: number };
    takeProfitPips: { min: number; max: number };
  };
  live?: {
    open: boolean;
    state: string;
    label: string;
    requestStatus: string;
    summary: string;
  };
};

export type SetupResult = {
  started: boolean;
  executed: boolean;
  account: "demo" | "live";
  ruleDocId?: string;
  tradedSymbolNote?: string;
  live?: { open: boolean; state: string; label: string; summary: string };
};

export type ConditionParam = {
  type: string; default: unknown; choices: string[] | null;
  min: number | null; max: number | null; required: boolean;
};
export type ConditionSpec = {
  id: string;
  doc: string;
  params: Record<string, ConditionParam>;
  /**
   * Whether this condition, with its own defaults, points at a SIDE.
   *
   * Six of the twelve do. The rest are filters — volatility, session,
   * weekday, spread, position count — which say WHEN to trade and never
   * which way. A rule whose `sides` is BOTH is refused with
   * DIRECTION_AMBIGUOUS unless a satisfied condition implies one, which is
   * why the builder opens with a directional condition rather than the
   * alphabetically first.
   *
   * Computed by the server, never re-derived here: a list of directional ids
   * in the browser would be a second copy of that fact, drifting the first
   * time a condition is added.
   */
  impliesDirection?: boolean;
};

export type ConditionResult = { id: string; passed: boolean | null; detail: string };
export type Decision = {
  verdict: "BUY" | "SELL" | "CLOSE" | "HOLD" | "REJECT";
  reason: string; conditions: ConditionResult[];
  executable: boolean; refusalCode: string | null; confidence: number | null;
};
/** Server-built explanation of a decision. `blockedBy.category` says who
 *  stopped it; "unknown" means the code has no description yet. */
export type DecisionExplanation = {
  outcome: "setup" | "no_setup" | "refused" | "close" | "unknown";
  headline: string;
  met: { id: string; params: Record<string, unknown>; detail: string | null }[];
  unmet: { id: string; params: Record<string, unknown>; detail: string | null }[];
  unknown: { id: string; params: Record<string, unknown>; detail: string | null }[];
  blockedBy: { category: "strategy" | "risk_guard" | "broker" | "infrastructure" | "account" | "unknown";
               code: string; guard: string | null; sentence: string } | null;
  dataUsed: { symbol: string | null; snapshotTs: number | null; ruleDocId: string | null; ruleDocVersion: number | null };
};
export type PreviewResult = { decision: Decision; explanation?: DecisionExplanation; executable: false; wouldTrade: boolean };

export type JournalEntry = {
  entryId: string; kind: string; status: string | null; ts: number;
  symbol: string | null; accountId: string | null; environment?: "demo" | "live" | null;
  ruleDocId: string | null;
  decision?: Decision; error?: string | null; correlationId: string;
  /** Derived by the server from `decision` when read; not part of the stored record. */
  explanation?: DecisionExplanation;
  /** The market reading the entry was made against. A `signal` entry carries
   *  the price the setup qualified at, which is the one number a client needs
   *  to act on it themselves — at that level nothing else will. */
  snapshot?: { symbol?: string | null; price?: number | null } | null;
};
export type JournalPage = {
  status: "ok"; entries: JournalEntry[]; total: number;
  limit: number; offset: number; hasMore: boolean;
  /** Entries the index names that the store could not produce for this page.
   *  Absent on a server that predates the field. Never read as zero when
   *  absent is all that is known. */
  unreadable?: number;
};

export type Notification = {
  id: string; type: string; level: "info" | "warning" | "critical";
  title: string; body: string; ts: number; readAt: number | null;
  /** Where to go to act on it, when there is somewhere. A signal points at
   *  the journal, which keeps the setup after this list has rotated past it. */
  link?: string | null;
};
export type NotificationPage = {
  status: "ok"; notifications: Notification[]; total: number;
  unread: number; hasMore: boolean;
};

/**
 * A setup the engine proposed and will NOT place until the client answers.
 *
 * Every optional field here is optional because the server refuses to invent
 * it. `price` and `reasoning` come from the engine's alert, which is a
 * separate write from the proposal itself, so they can genuinely be unknown —
 * `detailKnown` says which case this is, and the card shows "not recorded"
 * rather than an empty space that reads as nothing to say.
 *
 * `actionable` and `refusal` are the SERVER's verdict on whether approving
 * would be accepted. The browser disables a button from them rather than
 * deciding for itself what the rules are: a second copy of that decision
 * would be the one that let a client press Approve on a setup the backend
 * then refused.
 */
export type PendingApproval = {
  symbol: string;
  side: "BUY" | "SELL";
  price: number | null;
  confidence: number | null;
  reasoning: string | null;
  keyFactors: string[];
  detailKnown: boolean;
  proposedAt: number;
  intentId?: string;
  ageSec: number;
  expiresAt: number;
  expiresInSec: number;
  expired: boolean;
  actionable: boolean;
  refusal: string | null;
  /** What each answer does, in the server's words. Absent on an older server. */
  ifApprove?: string;
  ifIgnore?: string;
};
export type ApprovalRead = {
  /** "ok" means we read the account. "unknown" means we could not. */
  status: "ok" | "unknown";
  approval?: PendingApproval | null;
  /** A proposal is stored and could not be read. It can only be dismissed. */
  unreadable?: boolean;
  reason?: string;
};
export type ApprovalResult = {
  status: "ok";
  /** "placed" — the order went through. "unknown" — the broker never said. */
  outcome?: "placed" | "unknown" | "refused";
  order?: {
    symbol: string; side: string; price: number | null;
    units: number | null; stopLoss: number | null; takeProfit: number | null;
  } | {
    orderId: number; status: string; replayed: true;
    fillPrice?: number | null; ticket?: string | null;
  } | null;
  detail?: string;
  rejected?: boolean;
  alreadyGone?: boolean;
};

/** GET performance. Closed trades the ENGINE recorded, from the same maths the
 *  the web app bot used. `profit_factor` is null with `noLosses: true` when there
 *  was no losing trade; a group with `thin: true` has fewer than `minTrades`
 *  trades and is not evidence. status "unavailable" means the journal could not
 *  be read — never to be shown as zero trades. */
export type PerfSummary = {
  trades: number; wins: number; losses: number; win_rate: number | null;
  net: number | null; profit_factor: number | null; expectancy: number | null;
  max_drawdown: number | null; avg_win: number | null; avg_loss: number | null;
  best: number | null; worst: number | null; noLosses: boolean;
  r: { trades: number; expectancy_R: number | null; win_rate_R: number | null } | null;
};
export type PerfEvidence = { level: "insufficient" | "early" | "readable"; trades: number; text: string };
export type PerfGroup = PerfSummary & { id: string; label: string; thin: boolean; evidence?: PerfEvidence };
export type PerformanceRead =
  | { status: "unavailable"; reason: string; brokerStatus?: string | null }
  | {
    status: "ok"; period: "today" | "week" | "month" | "all"; mode: "demo" | "live" | "all";
    summary: PerfSummary; byStrategy: PerfGroup[]; bySymbol: PerfGroup[];
    minTrades: number; excluded: { unknownMode: number; otherMode: number };
    journalTrades: number; note: string;
    /** Where the closed trades come from: the broker's deal history, joined to
     *  the engine's journal only to learn the strategy. */
    source: { closedTrades: string; windowDays: number; journalReadable: boolean;
              attributed: number; unattributed: number };
  };

/** GET trades. Closed trades from the broker's deal history, newest first, with
 *  the daily and equity series the server built from them. Amounts carry no
 *  currency (`currency` is null: it is not read). `unavailable` is never to be
 *  shown as "no trades". */
/** Plain-language explanation of one closed trade — why it opened, what it
 *  risked, and why it closed. Never a profit/performance claim: it describes
 *  what happened and why, not how well it turned out. Any field can be null
 *  on a trade the engine did not open, or one logged before this shipped. */
export type TradeExplanation = {
  headline: string; entry: string; exit: string | null; closeReasonCode: string | null;
  risk: string | null; stops: string | null; reasoning: string | null;
  signal: Record<string, unknown> | null;
};
export type TradeRow = {
  positionId: string | null; symbol: string | null; side: string | null; units: number | null;
  openedAt: number | null; closedAt: number; durationS: number | null;
  entry: number | null; exit: number | null; net: number | null;
  gross: number | null; swap: number | null; commission: number | null;
  strategyId: string | null; strategy: string | null;
  explanation: TradeExplanation;
  slPips: number | null; tpPips: number | null; slPrice: number | null; tpPrice: number | null;
};
export type TradesRead =
  | { status: "unavailable"; reason: string; brokerStatus?: string | null }
  | {
    status: "ok"; mode: "demo" | "live" | "all"; accountMode: string; accountId?: string | null;
    days: number; currency: string | null; trades: TradeRow[];
    summary: { trades: number; net: number; wins: number; losses: number };
    daily: { date: string; net: number; trades: number; wins: number; losses: number }[];
    equity: { t: number; equity: number }[];
    excluded: { otherMode: number; undated: number; unusableForCurve: number };
    source: { closedTrades: string; journalReadable: boolean; labelled: number };
    note: string;
  };

/** GET account-kinds. The type of each linked account as cTrader reported it. */
export type AccountKind = {
  ctid: number | string; label?: string | null; kind: "demo" | "live" | "unverified";
  basis: string; selected: boolean;
  liveState: "not_enabled" | "pilot_unconfigured" | "in_pilot" | "not_in_pilot" | "unverified" | null;
  liveText: string;
};
export type AccountKindsRead = {
  status: "ok"; connected: boolean; accounts: AccountKind[];
  summary: { demo: number; live: number; unverified: number };
};

/** POST emergency/stop. Every claim here is the server's and was measured:
 *  `allFlat` is true only when a fresh read of the account found nothing open,
 *  `closes` is null when the client chose to stop without closing, and a
 *  position in any outcome other than closed/already_closed is NOT closed. */
export type EmergencyResult = {
  status: "ok";
  automation: { stopped: boolean; alreadyStopped: boolean; error: string | null };
  positions: { readable: boolean; reason: string | null; found: number | null;
               notAttempted?: number } | null;
  closes: { positionId: string; symbol: string | null; side: string | null;
            outcome: "closed" | "already_closed" | "partial" | "refused" | "unknown" | "failed";
            code?: string; detail?: string }[] | null;
  verified: { readable: boolean; stillOpen: number | null; reason?: string } | null;
  allFlat: boolean | null;
  sentence: string;
};

/** "Why isn't it trading?" — GET automation/why. The verdict and its sentence
 *  are the SERVER's; the browser shows them and never re-derives a reason.
 *
 *  `skips` (this process's last refusals, lost on restart) and `recorded`
 *  (the persistent decision log) are different lists and are not merged.
 *  `recordedCount` of 0 means the log holds nothing, which is NOT the same as
 *  "the loop had no reason" — the screen words it accordingly. */
export type WhyRead = {
  status: "ok";
  state: "stopped" | "running" | "paused" | "blocked";
  reason: "halted" | "paused" | "stopped" | "blocked" | "loop_inactive" | "level_no_orders"
    | "position_open" | "market_closed" | "watching" | "risk_holding";
  riskGuard: RiskGuard;
  summary: string;
  level: "signals" | "approval" | "full" | null;
  levelLabel: string | null;
  loopActive: boolean | null;
  marketOpen: boolean | null;
  halted: boolean;
  openPosition: { symbol: string | null } | null;
  maxPositions: number | null;
  skipsToday: number | null;
  skips: { time: string; reason: string }[];
  recorded: { at: number | null; symbol: string | null; reason: string }[];
  recordedCount: number;
  recordedReadable: boolean;
  /** The newest check the rule made on a closed bar (journal), when it has made one. */
  latestCheck?: { at: number | null; symbol: string | null; verdict: string | null; reason: string } | null;
};

export type RiskGuard = { state: "ok" | "holding" | "unknown"; reasons: string[] };

export type AutomationState = {
  state: "stopped" | "running" | "paused" | "blocked";
  /** What was stored. Distinct from `state`, which is what the loop is doing. */
  desiredState?: "stopped" | "running" | "paused" | "blocked";
  /** Whether this process is actually running the loop. Null if it could not be read. */
  loopActive?: boolean | null;
  /** Why the chip is not RUNNING. Set when the stored record was stale. */
  blockReason?: string | null;
  /** The weekend sentence, present only while the forex week is shut. */
  marketMessage?: string | null;
  ruleDocId: string | null; mode: "demo" | null; startedAt: number | null;
  /** WHAT "RUNNING" MEANS, which the state on its own does not say.
   *
   *  The engine has three levels and they differ by whether a setup becomes
   *  an order. The status strip showed the same RUNNING for all three, so a
   *  client at Signals Only read it as "it is trading for me".
   *
   *  The label and the verdict are the SERVER's, never assembled here: which
   *  levels place orders is a decision about money, and a second copy of it
   *  in the browser would be free to drift from the one the loop obeys.
   *  Null when nothing is running — there is no level to report. */
  level?: "signals" | "approval" | "full" | null;
  /** The Risk Guard's last report, as the loop published it. "unknown" is a
   *  guard that has not reported — it is never to be shown as "active". */
  riskGuard?: RiskGuard;
  /** True while the loop sits out the weekend close window. It idles before it
   *  publishes a Risk Guard report, so a loop revived on a Saturday has none —
   *  this says why, so the chip is not read as a guard that failed to start.
   *  Null when the server could not read its clock. */
  marketClosed?: boolean | null;
  levelLabel?: string | null;
  levelBlurb?: string | null;
  levelExecutes?: boolean | null;
  /** WHETHER STOPPING ALSO CLOSED WHAT WAS OPEN, which it does not.
   *
   *  §8.1 of the live-execution specification requires a stop to flatten or
   *  explicitly DECLINE to flatten, and say which. The server has always
   *  answered correctly — `flattened: false`, `flattenDeclined: true`, and a
   *  sentence saying the position stays at the broker with its stop and
   *  target — and this type did not carry the fields, so the browser threw
   *  the whole answer away and said "Automation is now stopped".
   *
   *  That is the most expensive silence in the product. A client with a
   *  losing position presses Stop, reads "stopped", and closes the tab. The
   *  position is still open at their broker. The only place the truth
   *  appeared was a notification on a page they were never sent to.
   *
   *  The sentence is the SERVER's. What a stop does to real exposure is not
   *  a thing to keep a second copy of in a browser. */
  flattened?: boolean;
  flattenDeclined?: boolean;
  flattenReason?: string | null;
  /** Set when no loop was stopped in the process that took the Stop request. */
  stopNote?: string | null;
  loopStoppedHere?: boolean;
};

/* ── account data: export and deletion ───────────────────────────────── */

/** GET /account/export: everything held about the caller, as JSON. */
export type AccountExport = {
  ok: true;
  exportedAt: string;
  data: Record<string, unknown>;
};

/** DELETE /account: counts per category, and whether the login itself went. */
export type AccountDeletion = {
  ok: true;
  deleted: Record<string, number>;
  authUserDeleted: boolean;
  /** What the server could not do for the person, in plain words. */
  note?: string;
};

/** The code given to a 404/501: the endpoint is not deployed on this server. */
export const ENDPOINT_NOT_DEPLOYED = "NOT_DEPLOYED";

/**
 * A missing route is not a failed request, it is a server that has not been
 * updated yet. Said calmly and kept distinct, so the page does not alarm
 * somebody over something they cannot fix and nothing was changed.
 */
function notDeployed<T>(r: ApiResult<T>, what: string): ApiResult<T> {
  if (r.ok || (r.status !== 404 && r.status !== 501)) return r;
  return fail(r.status, ENDPOINT_NOT_DEPLOYED,
    `${what} is not available on this server yet. Nothing was changed. Please try again later.`);
}

export async function exportAccount(): Promise<ApiResult<AccountExport>> {
  const r = await api<AccountExport>("account/export",
    { timeoutMs: 60_000, timeoutMessage: "The export took too long. Try again in a moment." });
  if (r.ok && (typeof r.data.data !== "object" || r.data.data === null)) {
    return fail(200, "BAD_RESPONSE", "The export came back in a shape that could not be read.");
  }
  return notDeployed(r, "Export");
}

/** The caller must have typed DELETE; the server checks it again. */
export async function deleteAccount(confirm: string): Promise<ApiResult<AccountDeletion>> {
  const r = await api<AccountDeletion>("account", {
    method: "DELETE",
    body: { confirm },
    timeoutMs: 60_000,
    timeoutMessage: "Deleting is taking a while. Check Settings before trying again.",
  });
  return notDeployed(r, "Account deletion");
}
