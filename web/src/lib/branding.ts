/**
 * White-label tenant branding, loaded from the backend's `GET /api/branding`
 * and applied as CSS custom properties.
 *
 * `?brand=<slug>` on the page URL is forwarded to the API for instant live
 * previews (a prospective broker opens a link with their preset applied,
 * before any DNS or domain work exists). The API itself resolves by Host
 * header otherwise, so a request with no slug and no matching domain always
 * gets back the unmodified Apex4Traders default — this module never has to
 * know what "default" looks like to fall back to it.
 */
import { API_BASE } from "./api";
import { SUPPORT_EMAIL } from "./support";

export type Branding = {
  tenant_id: string;
  brand_name: string;
  logo_url: string;
  primary_color: string;
  accent_color: string;
  support_email: string;
  default_broker_platform: string;
  hide_apex_footer: boolean;
};

/**
 * The product's own branding, mirrored here only as a last-resort client-side
 * fallback (the network request failed outright). The backend's default
 * tenant record is the source of truth; this is not read on the happy path.
 */
export const APEX4TRADERS_BRANDING: Branding = {
  tenant_id: "default",
  brand_name: "Apex4Traders",
  logo_url: "/og-image.png",
  primary_color: "#B21E35",
  accent_color: "#D62B45",
  support_email: SUPPORT_EMAIL ?? "support@apex4traders.com",
  default_broker_platform: "ctrader",
  hide_apex_footer: false,
};

function isBranding(v: unknown): v is Branding {
  if (!v || typeof v !== "object") return false;
  const b = v as Record<string, unknown>;
  return (
    typeof b.tenant_id === "string" &&
    typeof b.brand_name === "string" &&
    typeof b.logo_url === "string" &&
    typeof b.primary_color === "string" &&
    typeof b.accent_color === "string" &&
    typeof b.support_email === "string" &&
    typeof b.default_broker_platform === "string" &&
    typeof b.hide_apex_footer === "boolean"
  );
}

/**
 * Fetch the active branding. `brandSlug` is normally read from the page's own
 * `?brand=` query param by the caller; passing it explicitly keeps this
 * function free of a `window` dependency so it can be unit tested directly.
 */
export async function fetchBranding(brandSlug?: string | null): Promise<Branding> {
  const qs = brandSlug ? `?brand=${encodeURIComponent(brandSlug)}` : "";
  const res = await fetch(`${API_BASE}/api/branding${qs}`, { credentials: "omit" });
  if (!res.ok) throw new Error(`branding fetch failed: ${res.status}`);
  const data: unknown = await res.json();
  if (!isBranding(data)) throw new Error("branding response had an unexpected shape");
  return data;
}

/**
 * Mirror the resolved branding onto `<html>` as CSS custom properties, so
 * `--brand-primary` / `--brand-accent` are available to every stylesheet
 * without a re-render. Values already passed the backend's own color
 * validation (sanitizeBranding), but this is still the point where an
 * untrusted-looking value would reach the DOM, so it is checked again rather
 * than trusted because the network response said so.
 */
const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;

export function applyBranding(branding: Branding, root: HTMLElement = document.documentElement): void {
  if (HEX_COLOR_RE.test(branding.primary_color)) {
    root.style.setProperty("--brand-primary", branding.primary_color);
  }
  if (HEX_COLOR_RE.test(branding.accent_color)) {
    root.style.setProperty("--brand-accent", branding.accent_color);
  }
  root.setAttribute("data-tenant", branding.tenant_id);
}
