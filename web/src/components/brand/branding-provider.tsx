"use client";
/**
 * Loads the active white-label tenant's branding and makes it available to
 * the tree via context, applying `--brand-primary` / `--brand-accent` as CSS
 * variables as a side effect.
 *
 * Mounted once near the root (see layout.tsx). On the product's own domain,
 * with no `?brand=` override, the request resolves to the unchanged
 * Apex4Traders default and this provider is a no-op in effect: the CSS
 * variables it sets match the color values the stylesheet already uses.
 *
 * A failed fetch (offline, backend down) leaves the DOM exactly as the
 * server rendered it — this never blocks first paint and never replaces
 * existing styling with a fallback of its own.
 */
import {
  createContext, useContext, useEffect, useMemo, useState,
} from "react";
import { APEX4TRADERS_BRANDING, applyBranding, fetchBranding, type Branding } from "@/lib/branding";

const BrandingContext = createContext<Branding>(APEX4TRADERS_BRANDING);

export function useBranding(): Branding {
  return useContext(BrandingContext);
}

export function BrandingProvider({ children }: { children: React.ReactNode }) {
  const [branding, setBranding] = useState<Branding>(APEX4TRADERS_BRANDING);

  useEffect(() => {
    let cancelled = false;
    const brandSlug = new URLSearchParams(window.location.search).get("brand");
    fetchBranding(brandSlug)
      .then((b) => {
        if (cancelled) return;
        setBranding(b);
        applyBranding(b);
      })
      .catch(() => {
        // Stay on the default; the page already rendered it.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const value = useMemo(() => branding, [branding]);

  return <BrandingContext.Provider value={value}>{children}</BrandingContext.Provider>;
}
