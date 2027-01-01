import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiResult } from "@/lib/api";

const charts: Record<string, unknown>[] = [];
vi.mock("@/components/chart/price-chart", () => ({
  PriceChart: (props: Record<string, unknown>) => { charts.push(props); return <div data-testid="chart" />; },
}));
let answer: ApiResult<unknown>;
const calls: { path: string; body: Record<string, unknown> }[] = [];
vi.mock("@/lib/api", async (orig) => ({
  ...(await orig<typeof import("@/lib/api")>()),
  api: vi.fn(async (path: string, init: { body: Record<string, unknown> }) => {
    calls.push({ path, body: init.body });
    return answer;
  }),
}));
vi.mock("@/lib/use-api", () => ({
  useRead: () => ({ loading: false, reload: vi.fn(), result: { ok: true, status: 200, data: { rules: [
    { ruleDocId: "r1", name: "London", state: "active", symbols: ["XAUUSD"], timeframe: "15m" }] } } }),
}));

import { BacktestResultCard, pips, runningPips, tradeMarkers, type BacktestResult, type BacktestTrade } from "./backtest-result";
import { SetupBacktest } from "./setup-backtest";
import { BacktestView } from "./simulation-views";

const T = 1_781_028_000;
const trade = (i: number, net: number, over: Partial<BacktestTrade> = {}): BacktestTrade => ({
  index: i * 4 + 1, exitIndex: i * 4 + 3, timestamp: T + (i * 4 + 1) * 3600, exitTimestamp: T + (i * 4 + 3) * 3600,
  side: "BUY", entry: 1.1, exit: 1.104, stop: 1.098, target: 1.104, exitReason: "target", nights: 1,
  pips: { gross: net + 3, spread: -1.5, slippage: -0.5, commission: -0.7, swap: -0.3, net }, ...over,
});
const result = (trades: BacktestTrade[], over = {}): BacktestResult => ({
  status: "ok", symbol: "EUR_USD", timeframe: "1h", trades, tradeCount: trades.length,
  candles: [{ time: T, open: 1.1, high: 1.1, low: 1.1, close: 1.1 }],
  pips: { gross: 40, spread: -1.5, slippage: -0.5, commission: -0.7, swap: -0.6, net: 36.7 },
  assumptions: { entry: "the open of the bar after the signal", stop: "20 pips", target: "40 pips",
    sameBarStopAndTarget: "counted as the stop", positions: "one at a time", spreadPips: 1.5, spreadSource: "entered",
    slippagePips: 0.5, commissionPips: 0.7, swapLongPips: -0.6, swapShortPips: null,
    swapCharged: "at 17:00 New York, three nights on Wednesday" },
  notModelled: ["partial fills", "market impact"], ...over,
});

beforeEach(() => { charts.length = 0; calls.length = 0; answer = { ok: true, data: result([trade(0, 36.7)]) }; });
afterEach(cleanup);

describe("numbers", () => {
  it("signs pips and adds trades up in order", () => {
    expect([pips(3.14), pips(-3.14), pips(0)]).toEqual(["+3.1", "−3.1", "0.0"]);
    expect(runningPips([trade(0, 10), trade(1, -25), trade(2, 5)])).toEqual({ points: [10, -15, -10], worst: 25 });
  });
  it("marks a buy below its bar and a sell above, coloured by the result after costs", () => {
    const [open, close] = tradeMarkers([trade(0, -2, { side: "SELL" })], true);
    expect(open).toMatchObject({ shape: "arrowDown", at: "above", label: "Sell", tone: "short" });
    expect(close).toMatchObject({ shape: "circle", at: "below", label: "−2.0", tone: "short" });
    expect(tradeMarkers([trade(0, 1, { exitTimestamp: undefined })], true)).toEqual([]);
  });
});

describe("the result", () => {
  it("draws the trades on the bars they were worked out from", () => {
    render(<BacktestResultCard result={result([trade(0, 36.7)])} />);
    expect(charts[0].candles).toHaveLength(1);
    expect(charts[0].markers).toHaveLength(2);
  });
  it("walks from the gross result to the net one", () => {
    render(<BacktestResultCard result={result([trade(0, 36.7)])} />);
    const costs = within(screen.getByRole("table", { name: /gross to net/ }));
    expect(costs.getAllByRole("cell").map((c) => c.textContent)).toEqual(["+40.0", "−1.5", "−0.5", "−0.7", "−0.6", "+36.7"]);
  });
  it("states the assumptions, what is missing, and that a few trades prove nothing", () => {
    render(<BacktestResultCard result={result([trade(0, 36.7)])} />);
    expect(screen.getByText(/open of the bar after the signal/)).toBeTruthy();
    expect(screen.getByText(/buy −0.6 pips a night, sell not entered/)).toBeTruthy();
    expect(screen.getByText(/Not included: partial fills; market impact/)).toBeTruthy();
    expect(screen.getByRole("note").textContent).toMatch(/Only 1 trade\. .*too few/);
  });
  it("shows a chosen trade's entry, stop and target, and brings it into view", () => {
    render(<BacktestResultCard result={result([trade(0, 5)])} />);
    const row = within(screen.getAllByRole("table")[1]).getByRole("button");
    fireEvent.click(row);
    const last = charts.at(-1)!;
    expect((last.positions as { lines: { kind: string }[] }[])[0].lines.map((l) => l.kind)).toEqual(["entry", "stop", "target"]);
    expect(last.focus).toEqual({ from: -24, to: 28 });
    fireEvent.click(row);
    expect(charts.at(-1)!.focus).toBeNull();
  });
  it("lists the latest ten first and the rest on request", () => {
    render(<BacktestResultCard result={result(Array.from({ length: 12 }, (_, i) => trade(i, i)))} />);
    const table = screen.getAllByRole("table")[1];
    expect(within(table).getAllByRole("button")).toHaveLength(10);
    fireEvent.click(screen.getByRole("button", { name: "Show all 12" }));
    expect(within(table).getAllByRole("button")).toHaveLength(12);
  });
  it("says why nothing traded instead of showing zeros", () => {
    render(<BacktestResultCard result={result([], { mostRefusals: "spread above the limit" })} />);
    expect(screen.getByText(/No trade would have opened.*spread above the limit/)).toBeTruthy();
    expect(screen.queryByText("After costs")).toBeNull();
  });
  it("keeps an unread market apart from an empty result", () => {
    render(<BacktestResultCard result={{ status: "unavailable", reason: "EA offline" }} />);
    expect(screen.getByRole("alert").textContent).toContain("EA offline");
  });
});

describe("asking for one", () => {
  it("sends the rule's id and the costs, never bars or a rule from the browser", async () => {
    render(<BacktestView />);
    fireEvent.change(screen.getByLabelText(/Swap per night, buy/), { target: { value: "-0.6" } });
    fireEvent.click(screen.getByRole("button", { name: "Run backtest" }));
    await screen.findByRole("region", { name: "Backtest result" });
    expect(calls).toEqual([{ path: "backtest", body: { ruleDocId: "r1", symbol: "XAUUSD", timeframe: "15m", bars: 500,
      spreadPips: "1.5", slippagePips: "0.5", commissionPips: "0", swapLongPips: "-0.6", swapShortPips: "" } }]);
  });
  it("tests a setup only when asked, and drops the result when a choice changes", async () => {
    const setup = { symbols: ["EURUSD"], timeframe: "1h", strategy: "trend", stopLossPips: 20, takeProfitPips: 40 };
    const view = render(<SetupBacktest setup={setup} />);
    expect(calls).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Test on past prices" }));
    await screen.findByRole("region", { name: "Backtest result" });
    expect(calls[0].body.setup).toEqual(setup);
    expect(screen.getByText(/do not predict future performance/)).toBeTruthy();
    view.rerender(<SetupBacktest setup={{ ...setup, stopLossPips: 25 }} />);
    expect(screen.queryByRole("region", { name: "Backtest result" })).toBeNull();
  });
});
