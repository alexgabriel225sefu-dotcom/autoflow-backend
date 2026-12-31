/**
 * Loading and applying white-label tenant branding: the happy path, the
 * default fallback on a network failure, and rejection of an unexpected or
 * XSS-unsafe response shape so a compromised/misconfigured backend can't
 * push an arbitrary value onto the DOM.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { APEX4TRADERS_BRANDING, applyBranding, fetchBranding, type Branding } from "./branding";

const DEMO: Branding = {
  tenant_id: "demo-broker",
  brand_name: "Demo Broker FX",
  logo_url: "/demo-logo.png",
  primary_color: "#1D4ED8",
  accent_color: "#2563EB",
  support_email: "support@demo-broker.example",
  default_broker_platform: "ctrader",
  hide_apex_footer: true,
};

afterEach(() => {
  vi.unstubAllGlobals();
  document.documentElement.removeAttribute("style");
  document.documentElement.removeAttribute("data-tenant");
});

describe("fetchBranding", () => {
  it("returns the parsed branding on a 200 response", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: true, json: async () => DEMO }),
    );
    const result = await fetchBranding();
    expect(result).toEqual(DEMO);
  });

  it("forwards ?brand= as a query param", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => DEMO });
    vi.stubGlobal("fetch", fetchMock);
    await fetchBranding("demo-broker");
    const [url] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("brand=demo-broker");
  });

  it("throws on a non-OK response rather than returning a partial value", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 500 }));
    await expect(fetchBranding()).rejects.toThrow();
  });

  it("throws when the response does not look like a Branding object", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: true, json: async () => ({ hello: "world" }) }),
    );
    await expect(fetchBranding()).rejects.toThrow();
  });
});

describe("applyBranding", () => {
  it("sets --brand-primary, --brand-accent and data-tenant on the given root", () => {
    const root = document.createElement("html");
    applyBranding(DEMO, root);
    expect(root.style.getPropertyValue("--brand-primary")).toBe("#1D4ED8");
    expect(root.style.getPropertyValue("--brand-accent")).toBe("#2563EB");
    expect(root.getAttribute("data-tenant")).toBe("demo-broker");
  });

  it("refuses to set a CSS variable to a non-hex-color value", () => {
    const root = document.createElement("html");
    applyBranding({ ...DEMO, primary_color: "javascript:alert(1)" }, root);
    expect(root.style.getPropertyValue("--brand-primary")).toBe("");
  });

  it("applies the default Apex4Traders branding cleanly (no-op in effect)", () => {
    const root = document.createElement("html");
    applyBranding(APEX4TRADERS_BRANDING, root);
    expect(root.style.getPropertyValue("--brand-primary")).toBe(APEX4TRADERS_BRANDING.primary_color);
    expect(root.getAttribute("data-tenant")).toBe("default");
  });
});
