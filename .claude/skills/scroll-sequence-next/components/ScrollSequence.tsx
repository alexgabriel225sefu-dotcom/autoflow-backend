"use client";

import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import { useEffect, useRef, useState } from "react";
import { WebCodecsSource } from "@/lib/sequence/codec-source";
import type { FrameSource } from "@/lib/sequence/frame-source";
import { ImageSequenceSource } from "@/lib/sequence/image-source";
import type { Manifest, Mode } from "@/lib/sequence/types";

export type Caption = { from: number; to: number; title: string; body?: string };

type Props = {
  manifest: Manifest;
  mode?: Mode | "auto";
  scrollVh?: number;
  scrub?: number;
  captions?: Caption[];
  fit?: "cover" | "contain";
  tone?: "dark" | "light";
  captionPlacement?: "bottom" | "side";
  hud?: boolean;
};

const NO_CAPTIONS: Caption[] = [];

const mb = (bytes: number) => `${(bytes / 1024 / 1024).toFixed(1)} MB`;

export function ScrollSequence({
  manifest,
  mode = "auto",
  scrollVh = 500,
  scrub = 0.4,
  captions = NO_CAPTIONS,
  fit = "cover",
  tone = "dark",
  captionPlacement = "bottom",
  hud = false,
}: Props) {
  const sectionRef = useRef<HTMLElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const hudRef = useRef<HTMLPreElement>(null);
  const [progress, setProgress] = useState(0);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    gsap.registerPlugin(ScrollTrigger);
    const section = sectionRef.current!;
    const canvas = canvasRef.current!;
    const ctx = canvas.getContext("2d")!;
    const mobile = window.matchMedia("(max-width: 768px)").matches;
    const variant = mobile ? manifest.variants.mobile : manifest.variants.desktop;

    let source: FrameSource | null = null;
    let active: Mode = "frames";
    let target = 0;
    let drawn = -1;
    let raf = 0;
    let cancelled = false;

    const draw = () => {
      raf = 0;
      if (!source) return;
      const index = source.nearest(target);
      if (index >= 0 && index !== drawn) {
        const ratios = [canvas.width / variant.width, canvas.height / variant.height];
        const scale = fit === "cover" ? Math.max(...ratios) : Math.min(...ratios);
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        const w = variant.width * scale;
        const h = variant.height * scale;
        ctx.drawImage(source.cache.get(index)!, (canvas.width - w) / 2, (canvas.height - h) / 2, w, h);
        drawn = index;
      }
      if (hudRef.current) {
        hudRef.current.textContent =
          `${active === "webcodecs" ? "WebCodecs · 1 MP4" : `${source.frameCount} ${variant.frames.split(".").pop()!.toUpperCase()} frames`} · ` +
          `${mb(active === "webcodecs" ? variant.videoBytes : variant.framesBytes)}\n` +
          `frame ${drawn + 1}/${source.frameCount} (target ${target + 1})\n` +
          `${source.cache.size} decoded frames in memory · ${variant.width}x${variant.height}`;
      }
    };
    const schedule = () => {
      raf ||= requestAnimationFrame(draw);
    };

    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio, mobile ? 1.5 : 2);
      const fit = Math.min(1, variant.width / (canvas.clientWidth * dpr));
      canvas.width = Math.round(canvas.clientWidth * dpr * fit);
      canvas.height = Math.round(canvas.clientHeight * dpr * fit);
      drawn = -1;
      schedule();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(canvas);

    const stride = Math.max(manifest.gop, Math.ceil(manifest.frameCount / 24));
    const create = (kind: Mode): FrameSource =>
      kind === "webcodecs"
        ? new WebCodecsSource(variant, manifest.frameCount, manifest.version, stride, mobile ? 4 : 6)
        : new ImageSequenceSource(variant, manifest.frameCount, manifest.version, stride, mobile ? 20 : 32);

    const start = async () => {
      active = mode === "frames" || !WebCodecsSource.supported ? "frames" : "webcodecs";
      const report = (loaded: number, total: number) => setProgress(loaded / total);
      source = create(active);
      source.onFrame = schedule;
      try {
        await source.load(report);
      } catch (error) {
        if (active === "frames") throw error;
        console.warn("WebCodecs unavailable, falling back to frames:", error);
        source.dispose();
        if (cancelled) return;
        active = "frames";
        source = create(active);
        source.onFrame = schedule;
        await source.load(report);
      }
    };

    let context: gsap.Context | undefined;
    start()
      .then(() => {
        if (cancelled || !source) return;
        setReady(true);
        const frames = source;
        const state = { frame: 0 };
        context = gsap.context(() => {
          const trigger = { trigger: section, start: "top top", end: "bottom bottom", scrub };
          gsap.to(state, {
            frame: frames.frameCount - 1,
            ease: "none",
            scrollTrigger: trigger,
            onUpdate: () => {
              const next = Math.round(state.frame);
              if (next === target) return;
              frames.request(next, next > target ? 1 : -1);
              target = next;
              schedule();
            },
          });

          const timeline = gsap.timeline({ scrollTrigger: trigger });
          gsap.utils.toArray<HTMLElement>("[data-caption]", section).forEach((el, i) => {
            const { from, to } = captions[i];
            timeline
              .fromTo(el, { autoAlpha: 0, y: 40 }, { autoAlpha: 1, y: 0, duration: 0.05 }, from)
              .to(el, { autoAlpha: 0, y: -40, duration: 0.05 }, to - 0.05);
          });
          timeline.set({}, {}, 1);
        }, section);
        frames.request(0, 1);
        schedule();
      })
      .catch(console.error);

    return () => {
      cancelled = true;
      cancelAnimationFrame(raf);
      observer.disconnect();
      context?.revert();
      source?.dispose();
    };
  }, [manifest, mode, scrub, captions, fit]);

  const light = tone === "light";
  const side =
    captionPlacement === "side"
      ? "lg:inset-x-auto lg:top-1/2 lg:bottom-auto lg:left-[6vw] lg:mx-0 lg:max-w-[28vw] lg:-translate-y-1/2 lg:px-0 lg:text-left"
      : "";

  return (
    <section ref={sectionRef} className="relative" style={{ height: `${scrollVh}vh` }}>
      <div
        className={`sticky top-0 h-svh overflow-hidden ${light ? "bg-white text-neutral-950" : "bg-black text-white"}`}
      >
        <img
          src={`${manifest.poster}?v=${manifest.version}`}
          alt=""
          fetchPriority="high"
          className={`absolute inset-0 h-full w-full ${fit === "cover" ? "object-cover" : "object-contain"}`}
        />
        <canvas ref={canvasRef} className="absolute inset-0 h-full w-full" />

        {captions.map((caption) => (
          <div
            key={caption.title}
            data-caption
            className={`invisible absolute inset-x-0 bottom-[14vh] mx-auto max-w-2xl px-6 text-center ${side}`}
          >
            <h2 className={`text-4xl font-semibold tracking-tight text-balance ${side ? "lg:text-5xl" : "sm:text-6xl"}`}>{caption.title}</h2>
            {caption.body && <p className="mt-4 text-lg text-pretty opacity-70">{caption.body}</p>}
          </div>
        ))}

        {!ready && (
          <div className="absolute inset-x-0 bottom-8 mx-auto w-48">
            <div className="h-0.5 overflow-hidden rounded bg-current/20">
              <div className="h-full bg-current transition-[width]" style={{ width: `${progress * 100}%` }} />
            </div>
          </div>
        )}

        {hud && (
          <pre
            ref={hudRef}
            className="absolute top-16 left-4 rounded-lg bg-black/60 px-3 py-2 font-mono text-xs leading-5 text-white backdrop-blur"
          />
        )}
      </div>
    </section>
  );
}
