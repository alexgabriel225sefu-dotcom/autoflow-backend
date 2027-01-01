// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { AccountsDuo } from "./accounts-duo";
import type { AutomationState, CtAccount, Execution, Mt5Status } from "@/lib/api";

const accounts: CtAccount[] = [{ ctid: 111, mode: "demo" }, { ctid: 222, mode: "live" }];
const closed = {
  accountMode: "demo", canAutomate: true, liveExecutionEnabled: false,
  liveGate: { open: false, status: "closed", summary: "Live is not enabled for this account yet.", conditions: [], missing: [], request: { status: "none" }, checkoutOpen: false },
} as unknown as Execution;
const running = { state: "running", ruleDocId: "r", mode: "demo", startedAt: 1 } as unknown as AutomationState;

describe("AccountsDuo", () => {
  it("shows demo and live next to each other", () => {
    render(<AccountsDuo accounts={accounts} selected={{ ctid: 111, mode: "demo" }} execution={closed} running={null} />);
    expect(screen.getByText("Demo account")).toBeDefined();
    expect(screen.getByText("Live account")).toBeDefined();
    expect(screen.getByText("#111")).toBeDefined();
    expect(screen.getByText("#222")).toBeDefined();
  });

  it("never says live is available when the server says it is not", () => {
    const { container } = render(<AccountsDuo accounts={accounts} selected={null} execution={closed} running={null} />);
    expect(screen.getByText("Not enabled yet")).toBeDefined();
    expect(container.textContent).not.toMatch(/cleared|automating/i);
  });

  it("says the balance is being read, not unknown, while the read is on its way", () => {
    const { container, rerender } = render(<AccountsDuo accounts={accounts} selected={{ ctid: 111, mode: "demo" }} execution={closed} running={null} figuresLoading />);
    expect(container.textContent).toMatch(/Reading balance and equity/);
    expect(container.textContent).not.toMatch(/Balance unknown/);
    // Once the read has answered with nothing for this account, it is unknown.
    rerender(<AccountsDuo accounts={accounts} selected={{ ctid: 111, mode: "demo" }} execution={closed} running={null} figures={[]} />);
    expect(container.textContent).toMatch(/Balance unknown/);
  });

  it("does not offer to start a demo that is already running", () => {
    const { container } = render(<AccountsDuo accounts={accounts} selected={{ ctid: 111, mode: "demo" }} execution={closed} running={running} />);
    const demo = container.querySelector('[data-kind="demo"]');
    expect(demo?.textContent).toMatch(/Manage automation/);
    expect(demo?.textContent).not.toMatch(/Start on demo/);
  });

  it("marks only the account that is actually running", () => {
    const { container } = render(<AccountsDuo accounts={accounts} selected={{ ctid: 111, mode: "demo" }} execution={closed} running={running} />);
    expect(container.querySelector('[data-kind="demo"]')?.getAttribute("data-active")).toBe("true");
    expect(container.querySelector('[data-kind="live"]')?.getAttribute("data-active")).toBeNull();
  });

  // Bug (g): when MT5 is the active broker, a leftover cTrader
  // `selected: { mode: "live" }` must never make the live card read as
  // automating, and the demo card must follow MT5, not the stale selection.
  const mt5Active: Mt5Status = {
    status: "ok", provider: "mt5", linked: true, connected: true,
    lastSyncAgoSec: 2, mode: "demo", isCurrentBroker: true, canActivate: false,
    eaTimeframeMinutes: 5, login: 42, server: "Demo-Server-1",
  };

  it("follows MT5 as the active account, not a stale cTrader selection", () => {
    const { container } = render(
      <AccountsDuo accounts={accounts} selected={{ ctid: 222, mode: "live" }}
                   execution={closed} running={running} mt5={mt5Active} />);
    expect(container.querySelector('[data-kind="demo"]')?.getAttribute("data-active")).toBe("true");
    expect(container.textContent).toMatch(/MT5 #42/);
    expect(container.textContent).toMatch(/Demo-Server-1/);
  });

  it("never shows the live card as automating when MT5 is active, even with a "
     + "stale cTrader live selection", () => {
    const { container } = render(
      <AccountsDuo accounts={accounts} selected={{ ctid: 222, mode: "live" }}
                   execution={closed} running={running} mt5={mt5Active} />);
    expect(container.querySelector('[data-kind="live"]')?.getAttribute("data-active")).toBeNull();
  });
});
