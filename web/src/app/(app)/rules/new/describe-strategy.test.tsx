import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BLANK, toDoc, type Draft } from "@/components/app/rule-form";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", async (original) => ({ ...(await original<object>()), api }));

import { DescribeStrategy, type FromText } from "./describe-strategy";

const rule = { ...toDoc({ ...BLANK, symbols: "XAUUSD", riskPercent: "0.5" }), automationLevel: undefined };
const answer: FromText = {
  rule,
  used: [{ field: "symbols", step: "basics", label: "Instruments", quote: "gold" }],
  defaults: ["Timeframe: 1h"],
  leftovers: [{ quote: "head and shoulders", reason: "The builder has no setting for this." }],
  missing: [{ step: "entry", text: "When to enter: add at least one entry condition." }],
};
const start: Draft = { ...BLANK, name: "Mine", automationLevel: "approval" };
const onStep = vi.fn();
const seen = vi.fn();
const latest = () => seen.mock.lastCall?.[0] as Draft;

function Host() {
  const [draft, setDraft] = useState(start);
  useEffect(() => { seen(draft); }, [draft]);
  return <DescribeStrategy draft={draft} onDraft={setDraft} onStep={onStep} />;
}
const serve = (post: unknown, available = true) => api.mockImplementation(async (_p: string, init?: { method?: string }) =>
  init?.method === "POST" ? post : { ok: true, status: 200, data: { available } });
const button = () => screen.getByRole("button", { name: /Fill in the rule/ }) as HTMLButtonElement;
async function describeIt(text = "gold, risk 0.5%") {
  render(<Host />);
  fireEvent.change(await screen.findByLabelText(/Your strategy/), { target: { value: text } });
  fireEvent.click(button());
}

describe("DescribeStrategy", () => {
  beforeEach(() => { api.mockReset(); onStep.mockReset(); seen.mockReset(); });
  afterEach(cleanup);

  it("fills the builder, and leaves the name and who acts to the client", async () => {
    serve({ ok: true, status: 200, data: answer });
    await describeIt();
    await screen.findByText("Taken from your text");
    // The host reports its draft from an effect, which can run just after the
    // text is on the page.
    await waitFor(() => expect(latest().symbols).toBe("XAUUSD"));
    const now = latest();
    expect([now.symbols, now.riskPercent, now.name, now.automationLevel])
      .toEqual(["XAUUSD", "0.5", "Mine", "approval"]);
    expect(api).toHaveBeenLastCalledWith("rules/from-text",
      expect.objectContaining({ method: "POST", body: { text: "gold, risk 0.5%" } }));
    // One read and one question. Nothing is saved or started from here.
    expect(api).toHaveBeenCalledTimes(2);
  });

  it("shows what was used, filled in, not used and still needed", async () => {
    serve({ ok: true, status: 200, data: answer });
    await describeIt();
    const status = await screen.findByRole("status");
    for (const words of ["“gold”", "Timeframe: 1h", "“head and shoulders”", "no setting for this", "at least one entry"]) {
      expect(status.textContent).toContain(words);
    }
    fireEvent.click(screen.getByRole("button", { name: "Go to Entry" }));
    expect(onStep).toHaveBeenCalledWith("entry");
  });

  it("can be undone", async () => {
    serve({ ok: true, status: 200, data: answer });
    await describeIt();
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
    expect(latest()).toEqual(start);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("changes nothing when the text is not understood", async () => {
    serve({ ok: false, status: 422, code: "NOT_UNDERSTOOD", message: "No part of this could be turned into a rule." });
    await describeIt("tell me a joke please");
    await waitFor(() => expect(document.body.textContent).toContain("could be turned into a rule"));
    expect(latest()).toEqual(start);
    expect((screen.getByLabelText(/Your strategy/) as HTMLTextAreaElement).value).toBe("tell me a joke please");
  });

  it("needs a few words before it can be sent", async () => {
    serve(null);
    render(<Host />);
    fireEvent.change(await screen.findByLabelText(/Your strategy/), { target: { value: "buy" } });
    expect(button().disabled).toBe(true);
  });

  it("says so when there is no assistant", async () => {
    serve(null, false);
    render(<Host />);
    await screen.findByText(/not available right now/);
    expect(screen.queryByLabelText(/Your strategy/)).toBeNull();
  });
});
