import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const read = (name: string) => readFileSync(join(__dirname, name), "utf8");
const landing = [
  "page.tsx",
  "../components/landing/hero.tsx",
  "../components/landing/sections.tsx",
  "../components/landing/closing-sections.tsx",
  "../components/landing/engine.tsx",
  "../components/landing/film.tsx",
].map(read).join("\n");

describe("what the landing page says about platforms", () => {
  it("names cTrader and MetaTrader 5, and limits MetaTrader 5 to demo", () => {
    expect(landing).toContain("cTrader");
    expect(landing).toContain("<b>Through ApexBridge.</b> Demo accounts only.");
    // MetaTrader 4 is not connected, so it is not shown at all.
    expect(landing).not.toContain("MetaTrader 4");
    expect(landing).not.toMatch(/coming soon/i);
  });

  it("does not promise that a connector needs no install", () => {
    expect(landing).not.toMatch(/no install|install-free|nothing to install/i);
  });

  it("claims no affiliation with the platforms whose logos it shows", () => {
    expect(landing).toContain("No affiliation or endorsement is implied.");
  });

  it("says that live trading and white label are not available yet", () => {
    expect(landing).toContain("Not open yet");
    expect(landing).toContain("No payment is taken.");
    expect(landing).toContain("It is not available yet.");
  });

  it("uses no em dash or en dash in what a visitor reads", () => {
    expect(landing.replace(/\/\*[\s\S]*?\*\//g, "")).not.toMatch(/[—–]/);
  });
});
