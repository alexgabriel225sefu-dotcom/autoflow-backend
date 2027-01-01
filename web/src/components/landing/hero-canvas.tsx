"use client";

import { useEffect, useRef } from "react";
import { buildParticles, type Pixel, type Raster } from "./particle-shapes";
import { createParticleRenderer, type ParticleRenderer } from "./particle-renderer";
import { layoutFor, STILL_SECONDS } from "./particle-timeline";
import { OPENING_HERO_DELAY_MS } from "./opening-script";

const MAX_RATIO = 2;
/** Frames measured before deciding the device cannot keep up. */
const SAMPLE_FRAMES = 40;
const SLOW_FRAME_MS = 45;

const LINES = [
  [["Buy EURUSD", true]],
  [["when ", false], ["RSI is", true]],
  [["below 30", true]],
] as const;

function rasterise(
  width: number, height: number, paint: (g: CanvasRenderingContext2D) => void,
): Raster | null {
  const sheet = document.createElement("canvas");
  sheet.width = width;
  sheet.height = height;
  const g = sheet.getContext("2d", { willReadFrequently: true });
  if (!g) return null;
  paint(g);
  const { data } = g.getImageData(0, 0, width, height);
  const pixels: Pixel[] = [];
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const at = (y * width + x) * 4;
      if (data[at + 3] > 110) pixels.push([x, y, data[at] / 255]);
    }
  }
  return pixels.length > 0 ? { width, height, pixels } : null;
}

async function loadShapes(family: string): Promise<{ sentence: Raster; mark: Raster } | null> {
  const logo = new Image();
  logo.src = "/landing/mark.webp";
  // Only the first family: the stack also names a local stand-in font, and
  // load() rejects on a device that does not have it (Android has no Arial).
  // A font that fails to load is no reason to stop; the next one draws.
  const [first] = family.split(",");
  await Promise.allSettled([600, 300].map((w) => document.fonts.load(`${w} 80px ${first}`)));
  await logo.decode();
  const sentence = rasterise(1200, 520, (g) => {
    g.textBaseline = "middle";
    LINES.forEach((line, row) => {
      let x = 30;
      for (const [text, strong] of line) {
        g.font = `${strong ? 600 : 300} 158px ${family}`;
        g.fillStyle = strong ? "#fff" : "#777";
        g.fillText(text, x, 90 + row * 170);
        x += g.measureText(text).width;
      }
    });
  });
  const mark = rasterise(522, 456, (g) => {
    g.drawImage(logo, 0, 0, 522, 456);
    g.globalCompositeOperation = "source-in";
    g.fillStyle = "#fff";
    g.fillRect(0, 0, 522, 456);
  });
  return sentence && mark ? { sentence, mark } : null;
}

/** When the animation's clock starts: after the doors part, or right away. */
function startTime(): number {
  const opened = window.__a4tOpeningAt;
  const opening = document.documentElement.hasAttribute("data-opening");
  return opening && opened !== undefined ? opened + OPENING_HERO_DELAY_MS : performance.now();
}

/**
 * Thousands of points of light write a rule, become a chart, become the mark.
 * Decorative: the sentence is also in the page as text for the case where the
 * browser has no WebGL.
 */
export function HeroCanvas() {
  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const host = box.current;
    const surface = canvas.current;
    if (!host || !surface || typeof window.matchMedia !== "function") return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const labels = [...host.querySelectorAll<HTMLElement>("[data-level]")];
    let cancelled = false;
    let stop = () => {};

    const run = (shapes: { sentence: Raster; mark: Raster }) => {
      let renderer: ParticleRenderer | null = null;
      let phone: boolean | null = null;
      let maxRatio = MAX_RATIO;
      let frozen = still;
      let visible = true;
      let frame = 0;
      let start = startTime();
      let samples = 0;
      let sampleFrom = 0;
      const pointer = { x: 0, y: 0, strength: 0, goal: 0 };

      const render = (seconds: number) => {
        const lines = renderer?.draw(seconds, pointer) ?? [];
        labels.forEach((el, i) => {
          const line = lines[i];
          el.style.opacity = line ? String(line.labelOpacity) : "0";
          if (line) {
            el.style.transform =
              `translate(${line.labelX}px, ${line.labelY}px) translateY(-50%) scale(${line.labelScale})`;
          }
        });
      };
      const setUp = () => {
        const { clientWidth: w, clientHeight: h } = host;
        if (w === 0 || h === 0) return;
        const layout = layoutFor(w, h);
        if (!renderer || phone !== layout.phone) {
          renderer?.dispose();
          phone = layout.phone;
          renderer = createParticleRenderer(
            surface, buildParticles(shapes.sentence, shapes.mark, layout.phone));
        }
        if (!renderer) {
          host.dataset.fallback = "true";
          return;
        }
        renderer.resize(w, h, Math.min(window.devicePixelRatio || 1, maxRatio), layout);
        if (frozen) render(STILL_SECONDS);
      };
      /** Sharpness goes first, movement second. The page must stay smooth. */
      const checkSpeed = (now: number) => {
        if (samples === 0) sampleFrom = now;
        samples += 1;
        if (samples <= SAMPLE_FRAMES) return;
        const slow = (now - sampleFrom) / SAMPLE_FRAMES > SLOW_FRAME_MS;
        samples = 0;
        if (!slow) return;
        if (maxRatio > 1 && (window.devicePixelRatio || 1) > 1) maxRatio = 1;
        else frozen = true;
        setUp();
      };
      const tick = (now: number) => {
        frame = 0;
        if (!document.documentElement.hasAttribute("data-opening")) start = Math.min(start, now);
        pointer.strength += (pointer.goal - pointer.strength) * 0.12;
        render(Math.max(0, now - start) / 1000);
        checkSpeed(now);
        schedule();
      };
      const schedule = () => {
        if (!frame && visible && !frozen && !document.hidden) {
          frame = requestAnimationFrame(tick);
        }
      };
      const wake = () => { samples = 0; schedule(); };
      const move = (e: PointerEvent) => {
        if (e.pointerType !== "mouse") return;
        const r = host.getBoundingClientRect();
        pointer.x = e.clientX - r.left;
        pointer.y = e.clientY - r.top;
        pointer.goal = 1;
      };
      const leave = () => { pointer.goal = 0; };
      const lost = (e: Event) => { e.preventDefault(); frozen = true; host.dataset.fallback = "true"; };

      const size = new ResizeObserver(setUp);
      const seen = new IntersectionObserver(([entry]) => {
        visible = entry.isIntersecting;
        wake();
      });
      const area = host.parentElement ?? host;
      size.observe(host);
      seen.observe(host);
      area.addEventListener("pointermove", move);
      area.addEventListener("pointerleave", leave);
      document.addEventListener("visibilitychange", wake);
      surface.addEventListener("webglcontextlost", lost);
      setUp();
      schedule();

      stop = () => {
        cancelAnimationFrame(frame);
        size.disconnect();
        seen.disconnect();
        area.removeEventListener("pointermove", move);
        area.removeEventListener("pointerleave", leave);
        document.removeEventListener("visibilitychange", wake);
        surface.removeEventListener("webglcontextlost", lost);
        renderer?.dispose();
      };
    };

    loadShapes(getComputedStyle(host).fontFamily)
      .then((shapes) => {
        if (cancelled) return;
        if (shapes) run(shapes);
        else host.dataset.fallback = "true";
      })
      .catch(() => { if (!cancelled) host.dataset.fallback = "true"; });

    return () => { cancelled = true; stop(); };
  }, []);

  return (
    <div className="ld-light" ref={box} aria-hidden="true">
      <canvas ref={canvas} />
      <span data-level>Target</span>
      <span data-level>Stop</span>
      <p className="ld-light-text"><b>Buy EURUSD</b><br />when <b>RSI is</b><br /><b>below 30</b></p>
    </div>
  );
}
