"use client";

import { useEffect } from "react";
import { scroll } from "motion";
import { clamp01 } from "./particle-timeline";

const easeOut = (x: number) => 1 - (1 - clamp01(x)) ** 3;
const RISE_PX = 46;

/**
 * Scroll-driven movement for the server-rendered sections. The page is
 * complete without it: nothing is hidden until this has run, and with reduced
 * motion it never runs.
 *
 *  data-reveal        rises into place as it enters
 *  data-say           the sentence; its <b> phrases light up in turn
 *  data-say-field     the fields those phrases fill
 */
export function ScrollMotion() {
  useEffect(() => {
    const root = document.querySelector<HTMLElement>(".ld");
    if (!root || typeof window.matchMedia !== "function") return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

    const stops = [...root.querySelectorAll<HTMLElement>("[data-reveal]")].map((el) =>
      scroll((progress: number) => {
        const shown = easeOut(progress);
        el.style.opacity = String(shown);
        el.style.translate = shown === 1 ? "" : `0 ${(1 - shown) * RISE_PX}px`;
      }, { target: el, offset: ["start 0.94", "start 0.68"] }));

    const say = root.querySelector<HTMLElement>("[data-say]");
    if (say) {
      const phrases = [...say.querySelectorAll<HTMLElement>("b")];
      const fields = [...root.querySelectorAll<HTMLElement>("[data-say-field]")];
      stops.push(scroll((progress: number) => {
        phrases.forEach((el, i) =>
          el.style.setProperty("--lit", String(easeOut((progress - i * 0.1) / 0.12))));
        fields.forEach((el, i) => {
          el.style.opacity = String(0.15 + 0.85 * easeOut((progress - 0.12 - i * 0.12) / 0.12));
        });
      }, { target: say, offset: ["start 0.62", "start 0"] }));
    }
    return () => {
      stops.forEach((stop) => stop());
      root.querySelectorAll<HTMLElement>("[data-reveal], [data-say-field]").forEach((el) => {
        el.style.opacity = "";
        el.style.translate = "";
      });
    };
  }, []);
  return null;
}
