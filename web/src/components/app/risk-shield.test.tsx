import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const read = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/use-api", () => ({ useRead: () => read.current, whenSynced: () => "now" }));
vi.mock("@/lib/api", async (original) => ({ ...(await original<object>()), api }));

import { RiskShield, type Shield } from "./risk-shield";

const limits = { dailyLossPercent: 4, accountLossPercent: 25, maxConsecutiveLosses: 5, exposureAlertPercent: 5 };
const shield: Shield = {
  account: "mt5:42@Demo-A", limits, halt: null,
  bounds: {
    dailyLossPercent: { min: 0.5, max: 4 }, accountLossPercent: { min: 2, max: 25 },
    maxConsecutiveLosses: { min: 1, max: 5 }, exposureAlertPercent: { min: 0.5, max: 20 },
  },
};
const reload = vi.fn(async () => undefined);
const show = (data: Partial<Shield> = {}) => {
  read.current = { result: { ok: true, data: { ...shield, ...data } }, reload, loading: false, lastSync: 1 };
  render(<RiskShield />);
};
const daily = () => screen.getByLabelText(/Daily loss limit/) as HTMLInputElement;
const save = () => screen.getByRole("button", { name: "Save limits" }) as HTMLButtonElement;

describe("RiskShield", () => {
  beforeEach(() => { api.mockReset(); reload.mockClear(); });
  afterEach(cleanup);

  it("shows the account and its limits, with nothing to save yet", () => {
    show();
    expect(screen.getByText("MT5 42 on Demo-A")).toBeTruthy();
    expect(daily().value).toBe("4");
    expect(save().disabled).toBe(true);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("saves every limit as a number", async () => {
    api.mockResolvedValue({ ok: true, data: shield });
    show();
    fireEvent.change(daily(), { target: { value: "2.5" } });
    fireEvent.click(save());
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Saved"));
    expect(api).toHaveBeenCalledWith("risk/shield", { method: "PUT", body: { ...limits, dailyLossPercent: 2.5 } });
    expect(reload).toHaveBeenCalled();
  });

  it.each([["", "Enter a number from 0.5 to 4."], ["9", "Enter a number from 0.5 to 4."]])(
    "refuses %j before sending it", (value, message) => {
      show();
      fireEvent.change(daily(), { target: { value } });
      expect(screen.getByText(message)).toBeTruthy();
      expect(save().disabled).toBe(true);
    });

  it("needs a whole number of losing trades", () => {
    show();
    fireEvent.change(screen.getByLabelText(/Losing trades in a row/), { target: { value: "2.5" } });
    expect(screen.getByText("Enter a whole number.")).toBeTruthy();
  });

  it("keeps the typed value and says why when saving fails", async () => {
    api.mockResolvedValue({ ok: false, status: 503, code: "RISK_UNKNOWN", message: "try again later" });
    show();
    fireEvent.change(daily(), { target: { value: "2" } });
    fireEvent.click(save());
    await waitFor(() => expect(screen.getByText(/try again later/)).toBeTruthy());
    expect(daily().value).toBe("2");
  });

  it("explains a daily pause without offering a way around it", () => {
    show({ halt: { code: "DAILY_LOSS", reason: "today's loss is 4.2%", canResume: false } });
    expect(screen.getByRole("alert").textContent).toContain("Today's loss is 4.2%. You can still close");
    expect(screen.queryByRole("button", { name: "Resume trading" })).toBeNull();
  });

  it("lets the client resume an account pause", async () => {
    api.mockResolvedValue({ ok: true, data: shield });
    show({ halt: { code: "ACCOUNT_LOSS", reason: "below", canResume: true } });
    fireEvent.click(screen.getByRole("button", { name: "Resume trading" }));
    await waitFor(() => expect(reload).toHaveBeenCalled());
    expect(api).toHaveBeenCalledWith("risk/shield/resume", { method: "POST", body: undefined });
  });

  it("does not show defaults when the limits cannot be read", () => {
    read.current = { result: { ok: false, status: 503, code: "RISK_UNKNOWN", message: "down" }, reload, loading: false, lastSync: null };
    render(<RiskShield />);
    expect(screen.getByText(/New trades stay blocked/)).toBeTruthy();
    expect(screen.queryByLabelText(/Daily loss limit/)).toBeNull();
  });
});
