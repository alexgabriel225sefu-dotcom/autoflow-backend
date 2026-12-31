/**
 * The MT5 connect page is the only client-facing path to a bridge secret —
 * get these states wrong and an owner either can't onboard the EA at all, or
 * is invited to press "Activate" on a live account this deployment refuses
 * to trade on.
 */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

let routes: Record<string, unknown> = {};
const calls: { path: string; method?: string }[] = [];

vi.mock("@/lib/api", async (orig) => ({
  ...(await orig<typeof import("@/lib/api")>()),
  api: vi.fn(async (path: string, init?: { method?: string }) => {
    calls.push({ path, method: init?.method });
    const v = routes[path];
    return (typeof v === "function" ? v() : v)
      ?? { ok: false, status: 404, code: "NOT_FOUND", message: "no stub" };
  }) as never,
}));

import ConnectMt5Page from "./page";

const NOT_LINKED = { ok: true, data: {
  status: "not_connected", provider: "mt5", linked: false, connected: false,
  lastSyncAgoSec: null, mode: null, isCurrentBroker: false, canActivate: false,
} };

const DEMO_READY = { ok: true, data: {
  status: "ok", provider: "mt5", linked: true, connected: true,
  lastSyncAgoSec: 4, mode: "demo", isCurrentBroker: false, canActivate: true,
} };

const LIVE_SYNCED = { ok: true, data: {
  status: "ok", provider: "mt5", linked: true, connected: true,
  lastSyncAgoSec: 4, mode: "live", isCurrentBroker: false, canActivate: true,
} };

const ACTIVE_DEMO = { ok: true, data: {
  status: "ok", provider: "mt5", linked: true, connected: true,
  lastSyncAgoSec: 4, mode: "demo", isCurrentBroker: true, canActivate: true,
} };

async function mount() {
  await act(async () => { render(<ConnectMt5Page />); });
  await act(async () => { await Promise.resolve(); });
}

beforeEach(() => {
  routes = { "mt5/status": NOT_LINKED };
  calls.length = 0;
});

describe("not linked yet", () => {
  it("offers Step 1 to get a bridge secret", async () => {
    await mount();
    expect(await screen.findByText(/no mt5 bridge has been connected/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /generate bridge secret/i })).toBeTruthy();
  });

  it("generating a secret shows the once-only reveal and a Regenerate link", async () => {
    routes["mt5/connect"] = { ok: true, data: { mt5: { secret: "s3cr3t-abc", provider: "mt5" } } };
    await mount();
    fireEvent.click(await screen.findByRole("button", { name: /generate bridge secret/i }));
    expect(await screen.findByText("s3cr3t-abc")).toBeTruthy();
    expect(screen.getByText("ApexBridge 2.28")).toBeTruthy();
    expect(screen.getByText(/open market watch/i).textContent).toContain("once to any chart");
    expect(screen.getByText(/shown only once/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /regenerate/i })).toBeTruthy();
  });
});

describe("live account detected", () => {
  it("shows the live-closed notice and keeps Activate disabled even though the server allows it", async () => {
    routes["mt5/status"] = LIVE_SYNCED; // server canActivate: true
    await mount();
    expect(await screen.findByText(/live trading is closed on apex4traders/i)).toBeTruthy();
    const activate = screen.getByRole("button", { name: /activate mt5 as my broker/i });
    expect((activate as HTMLButtonElement).disabled).toBe(true);
  });

  it("still offers Disconnect — a secret that can never be activated must not be a dead end", async () => {
    // Found in Codex's review: Disconnect used to render only once MT5 was
    // the active broker, so a client whose EA reported MODE=REAL had no way
    // back from the connect page at all.
    routes["mt5/status"] = LIVE_SYNCED;
    await mount();
    expect(await screen.findByRole("button", { name: /disconnect mt5/i })).toBeTruthy();
  });
});

describe("linked but never activated (still on cTrader)", () => {
  it("offers Disconnect alongside the onboarding steps", async () => {
    routes["mt5/status"] = { ok: true, data: {
      status: "ok", provider: "mt5", linked: true, connected: true,
      lastSyncAgoSec: 4, mode: "demo", isCurrentBroker: false, canActivate: true,
    } };
    await mount();
    expect(await screen.findByRole("heading", { name: /step 1/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /disconnect mt5/i })).toBeTruthy();
  });
});

describe("verified demo account ready to activate", () => {
  it("enables Activate and calls mt5/activate on click", async () => {
    routes["mt5/status"] = DEMO_READY;
    routes["mt5/activate"] = { ok: true, data: { mt5: { activated: true, mode: "demo" } } };
    await mount();
    const activate = await screen.findByRole("button", { name: /activate mt5 as my broker/i });
    expect((activate as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(activate);
    await screen.findByRole("button", { name: /activate mt5 as my broker/i });
    expect(calls.some((c) => c.path === "mt5/activate" && c.method === "POST")).toBe(true);
  });
});

describe("already the active broker", () => {
  it("shows Regenerate/Disconnect instead of the onboarding steps", async () => {
    routes["mt5/status"] = ACTIVE_DEMO;
    await mount();
    expect(await screen.findByText(/mt5 is your active broker/i)).toBeTruthy();
    expect(screen.queryByText(/step 1/i)).toBeNull();
    expect(screen.queryByText(/step 2/i)).toBeNull();
    expect(screen.getByRole("button", { name: /disconnect mt5/i })).toBeTruthy();
  });

  it("surfaces an AUTOMATION_RUNNING disconnect refusal", async () => {
    routes["mt5/status"] = ACTIVE_DEMO;
    routes["mt5/disconnect"] = {
      ok: false, status: 409, code: "AUTOMATION_RUNNING",
      message: "Stop automation before disconnecting MT5.",
    };
    await mount();
    fireEvent.click(await screen.findByRole("button", { name: /disconnect mt5/i }));
    fireEvent.click(await screen.findByRole("button", { name: /yes, disconnect/i }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Stop automation before disconnecting MT5.");
  });

  it("asks for confirmation before revoking the EA's link, and explains "
     + "what that means, rather than disconnecting on the first click", async () => {
    routes["mt5/status"] = ACTIVE_DEMO;
    await mount();
    fireEvent.click(await screen.findByRole("button", { name: /disconnect mt5/i }));
    // No request fired yet — the first click only opens the confirmation.
    expect(calls.some((c) => c.path === "mt5/disconnect")).toBe(false);
    expect(await screen.findByText(
      /revokes the ea's link[\s\S]*no longer be able to sync[\s\S]*stop tracking any open mt5 positions/i,
    )).toBeTruthy();
    expect(screen.getByRole("button", { name: /yes, disconnect/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /cancel/i })).toBeTruthy();
  });

  it("Cancel backs out of the confirmation without disconnecting", async () => {
    routes["mt5/status"] = ACTIVE_DEMO;
    await mount();
    fireEvent.click(await screen.findByRole("button", { name: /disconnect mt5/i }));
    fireEvent.click(await screen.findByRole("button", { name: /cancel/i }));
    expect(calls.some((c) => c.path === "mt5/disconnect")).toBe(false);
    expect(await screen.findByRole("button", { name: /disconnect mt5/i })).toBeTruthy();
  });

  it("confirming calls mt5/disconnect", async () => {
    routes["mt5/status"] = ACTIVE_DEMO;
    routes["mt5/disconnect"] = { ok: true, data: { mt5: { disconnected: true } } };
    await mount();
    fireEvent.click(await screen.findByRole("button", { name: /disconnect mt5/i }));
    fireEvent.click(await screen.findByRole("button", { name: /yes, disconnect/i }));
    await act(async () => { await Promise.resolve(); });
    expect(calls.some((c) => c.path === "mt5/disconnect" && c.method === "POST")).toBe(true);
  });
});

it("shows stale sync time, upgrade guidance and unconfirmed execution", async () => {
  routes["mt5/status"] = { ok: true, data: { ...ACTIVE_DEMO.data, connected: false,
    lastSyncAgoSec: 91, lastSyncAt: 1000, eaVersion: "2.20", expectedEaVersion: "2.21",
    needsReconciliation: true, accountMismatch: true } };
  await mount();
  for (const label of [/^Stale$/, /00:16:40 GMT/, /reattach version 2.21/,
    /check positions and deal history/, /activated demo login/, /Experts log/]) {
    expect(screen.getByText(label)).toBeTruthy();
  }
});

it("says why new trades are paused", async () => {
  routes["mt5/status"] = { ok: true, data: { ...ACTIVE_DEMO.data,
    openBlockReason: "Update ApexBridge to v2.28. New trades are paused." } };
  await mount();
  expect(screen.getByRole("alert").textContent).toMatch(/Update ApexBridge to v2\.28/);
  expect(screen.getByRole("alert").textContent).toMatch(/still close positions/);
});

it("distinguishes a linked terminal with no heartbeat", async () => {
  routes["mt5/status"] = { ok: true, data: { ...NOT_LINKED.data, linked: true } };
  await mount();
  expect(screen.getByText("Disconnected")).toBeTruthy();
});
