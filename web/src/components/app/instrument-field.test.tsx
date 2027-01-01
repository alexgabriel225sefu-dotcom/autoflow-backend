// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { SYMBOLS } from "@/app/(app)/trade/trade-model";
import { COMMON_INSTRUMENTS, InstrumentField, toggleInstrument } from "./instrument-field";

afterEach(cleanup);
const chip = (name: string) => screen.getByRole("button", { name });

describe("InstrumentField", () => {
  it("offers exactly what the platform trades", () => {
    expect([...COMMON_INSTRUMENTS]).toEqual(SYMBOLS.map((s) => s.id));
  });

  it("draws a picture on every chip and beside the chosen name", () => {
    const { container } = render(<InstrumentField label="Symbol" value="EURUSD" onChange={() => {}} extra={["US30"]} />);
    for (const symbol of ["US30", ...COMMON_INSTRUMENTS]) expect(chip(symbol).querySelector("svg"), symbol).toBeTruthy();
    expect(container.querySelector(".ins-pick svg")).toBeTruthy();
    expect(chip("EURUSD").getAttribute("aria-pressed")).toBe("true");
    expect(chip("GBPUSD").getAttribute("aria-pressed")).toBe("false");
  });

  it("chooses with one press and still accepts a typed name", () => {
    const onChange = vi.fn();
    render(<InstrumentField label="Symbol" value="EURUSD" onChange={onChange} />);
    fireEvent.click(chip("XAUUSD"));
    fireEvent.change(screen.getByRole("textbox", { name: "Symbol" }), { target: { value: "EURUSD.r" } });
    expect(onChange.mock.calls).toEqual([["XAUUSD"], ["EURUSD.r"]]);
  });

  it("shows no picture for a name it does not know", () => {
    const { container } = render(<InstrumentField label="Symbol" value="EU" onChange={() => {}} />);
    expect(container.querySelector(".ins-pick svg")).toBeNull();
  });

  it("empties a filter when its chip is pressed again, and only a filter", () => {
    const onChange = vi.fn();
    const { rerender } = render(<InstrumentField label="Symbol" value="EURUSD" clearable onChange={onChange} />);
    fireEvent.click(chip("EURUSD"));
    rerender(<InstrumentField label="Symbol" value="EURUSD" onChange={onChange} />);
    fireEvent.click(chip("EURUSD"));
    expect(onChange.mock.calls).toEqual([[""], ["EURUSD"]]);
  });

  it("adds to and removes from a list without touching the other names", () => {
    expect(toggleInstrument("EURUSD, MyPair.x", "XAUUSD")).toBe("EURUSD, MyPair.x, XAUUSD");
    expect(toggleInstrument("eurusd,XAUUSD", "EURUSD")).toBe("XAUUSD");
    expect(toggleInstrument("", "EURUSD")).toBe("EURUSD");
  });
});
