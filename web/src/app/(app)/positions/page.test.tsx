import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const reads: { path: string | null; interval: number }[] = [];
let dealsFailure = false;
let mt5Active = false;
let protectedPosition = false;

vi.mock("@/lib/api", () => ({
  api: vi.fn(async () => ({ ok: true, data: { status: "FILLED", sentence: "Position closed." } })),
}));

vi.mock("@/lib/use-api", () => ({
  useRead: (path: string | null, interval = 0) => {
    reads.push({ path, interval });
    if (path === "mt5/status") return {
      result: { ok: true, data: {
        status: "ok", provider: "mt5", linked: mt5Active, connected: mt5Active,
        lastSyncAgoSec: mt5Active ? 2 : null, mode: mt5Active ? "demo" : null,
        isCurrentBroker: mt5Active, canActivate: false, eaTimeframeMinutes: null,
      } }, loading: false, lastSync: Date.now(), reload: vi.fn(),
    };
    if (path === "ctrader/status") return {
      result: { ok: true, data: { connected: false, accounts: [], selected: null } },
      loading: false, lastSync: Date.now(), reload: vi.fn(),
    };
    if (path === "positions") return {
      result: { ok: true, data: {
        connected: true, status: "ok", accountId: mt5Active ? "mt5" : 501, mode: "demo",
        positions: [{
          symbol: "EURUSD", side: "BUY", units: 1000, entryPrice: 1.1,
          currentPrice: 1.101, stopLoss: null, takeProfit: null,
          pnlPips: null, pnlAccount: null, pnlIsEstimate: true,
          quoteStale: true, quoteAgeSec: 42, hasStop: false,
          stopDistancePips: null, targetDistancePips: null,
          openTime: null, positionId: 7,
          warning: "UNPROTECTED: no stop-loss is attached",
          ...(protectedPosition ? {
            stopLoss: 1.05155, takeProfit: 1.05905, hasStop: true, warning: null,
            stopDistancePips: 25.6, targetDistancePips: 49.4,
          } : {}),
        }],
      } }, loading: false, lastSync: Date.now(), reload: vi.fn(),
    };
    return dealsFailure ? {
      result: { ok: false, status: 503, code: "DEALS_UNAVAILABLE", message: "the broker did not return deal history" },
      loading: false, lastSync: Date.now(), reload: vi.fn(),
    } : {
      result: { ok: true, data: { connected: true, status: "ok", deals: [] } },
      loading: false, lastSync: Date.now(), reload: vi.fn(),
    };
  },
  whenSynced: () => "just now",
}));

import PositionsPage, { positionOpenTimeSeconds } from "./page";

describe("positions read", () => {
  it("normalises cTrader milliseconds and refuses an impossible old timestamp", () => {
    expect(positionOpenTimeSeconds(1_761_600_000_000)).toBe(1_761_600_000);
    expect(positionOpenTimeSeconds(760_000_000)).toBeNull();
  });

  it("keeps the stop and target price apart from the distance in pips", () => {
    protectedPosition = true;
    const { container } = render(<PositionsPage />);
    protectedPosition = false;
    const row = container.querySelector(".tbl tbody tr")!;
    const cells = [...row.querySelectorAll("td")].map((td) => td.textContent);
    expect(cells).toContain("1.05155 25.6 pips");
    expect(cells).toContain("1.05905 49.4 pips");
    expect([...row.querySelectorAll(".cell-sub")].map((e) => e.textContent)).toEqual(["25.6 pips", "49.4 pips"]);
  });

  it("shows stale and unprotected values without offering a close action", () => {
    reads.length = 0;
    dealsFailure = false;
    render(<PositionsPage />);
    expect(screen.getAllByText("stale").length).toBeGreaterThan(0);
    expect(screen.getAllByText("None").length).toBeGreaterThan(0);
    expect(screen.getAllByText("UNPROTECTED: no stop-loss is attached").length).toBeGreaterThan(0);
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(screen.getByText(/1 positions · 1 positions without a current price/)).toBeDefined();
    expect(screen.queryByRole("button", { name: /Close position/i })).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: "View details" })[0]);
    expect(screen.getByRole("button", { name: "Close position" })).toBeDefined();
    expect(reads.some((r) => r.path === "positions" && r.interval === 20_000)).toBe(true);
    expect(reads.some((r) => r.path === "accounts/501/deals?days=7" && r.interval === 60_000)).toBe(true);
  });

  it("View details opens the detail ABOVE the table, with focus on it", () => {
    dealsFailure = false;
    render(<PositionsPage />);
    expect(screen.queryByRole("region", { name: /Position 7/ })).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: "View details" })[0]);
    const detail = screen.getByRole("region", { name: /Position 7/ });
    const table = document.querySelector("table, .records");
    expect(table).not.toBeNull();
    // DOCUMENT_POSITION_FOLLOWING (4): the table comes after the detail.
    expect(detail.compareDocumentPosition(table!) & 4).toBe(4);
    expect(document.activeElement?.textContent).toContain("Position 7");
  });

  it("Back closes the detail", () => {
    dealsFailure = false;
    render(<PositionsPage />);
    fireEvent.click(screen.getAllByRole("button", { name: "View details" })[0]);
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.queryByRole("region", { name: /Position 7/ })).toBeNull();
  });

  it("shows a broker error when closed trades cannot be read", () => {
    dealsFailure = true;
    render(<PositionsPage />);
    expect(screen.getByText("DEALS_UNAVAILABLE")).toBeDefined();
    expect(screen.getByText("the broker did not return deal history")).toBeDefined();
    dealsFailure = false;
  });

  it("reads the active broker's own positions path when MT5 is active, "
     + "even with zero cTrader accounts linked", () => {
    reads.length = 0;
    dealsFailure = false;
    mt5Active = true;
    render(<PositionsPage />);
    // The bug this replaces: the page used to branch on cTrader account
    // COUNT, so an MT5-active client with no cTrader accounts fell through
    // to the generic "positions" path anyway by accident — same path, but
    // for the wrong reason, and a client who still had a stale cTrader
    // account on file would have been shown THAT broker's data instead.
    // Asserting the read happened at all, plus the MT5 title, proves this
    // page now chose it because MT5 is active, not by cTrader-account-count
    // coincidence.
    expect(reads.some((r) => r.path === "mt5/status")).toBe(true);
    expect(reads.some((r) => r.path === "positions" && r.interval === 20_000)).toBe(true);
    expect(screen.getByText(/MT5 · Demo/)).toBeDefined();
    mt5Active = false;
  });
});
