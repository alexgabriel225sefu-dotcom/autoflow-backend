import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OPENING_KEY, OPENING_MS, OPENING_SCRIPT } from "./opening-script";

const html = document.documentElement;
const isOpen = () => html.hasAttribute("data-opening");
const run = () => new Function(OPENING_SCRIPT)();
const motion = (reduce: boolean) =>
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: reduce && query.includes("reduce") }));

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  html.removeAttribute("data-opening");
  history.replaceState(null, "", "/");
  motion(false);
});
afterEach(() => {
  window.dispatchEvent(new Event("wheel"));
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the opening", () => {
  it("plays on the first visit, ends by itself and does not come back", () => {
    run();
    expect(isOpen()).toBe(true);
    vi.advanceTimersByTime(OPENING_MS);
    expect(isOpen()).toBe(false);
    run();
    expect(isOpen()).toBe(false);
  });

  it.each(["pointerdown", "wheel", "touchmove", "keydown"])("ends at once on %s", (type) => {
    run();
    window.dispatchEvent(new Event(type));
    expect(isOpen()).toBe(false);
  });

  it("never plays with reduced motion, even when asked to replay", () => {
    motion(true);
    history.replaceState(null, "", "/?intro");
    run();
    expect(isOpen()).toBe(false);
  });

  it("does not stand in front of a link to a section", () => {
    history.replaceState(null, "", "/#pricing");
    run();
    expect(isOpen()).toBe(false);
  });

  it("can be replayed with ?intro", () => {
    localStorage.setItem(OPENING_KEY, "1");
    history.replaceState(null, "", "/?intro");
    run();
    expect(isOpen()).toBe(true);
  });

  it("leaves the page alone when storage is blocked", () => {
    vi.stubGlobal("localStorage", { getItem: () => { throw new Error("blocked"); } });
    run();
    expect(isOpen()).toBe(false);
  });
});
