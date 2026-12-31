"use client";

import { useEffect, useRef, useState, type CSSProperties } from "react";

const STEPS = [
  { plate: "Your words", title: "The AI points. It does not write.", body: "It marks the words in your sentence. If the words are not there, the value is not used." },
  { plate: "The rule", title: "The same data gives the same decision.", body: "The AI is not in this step. Your rule is checked by fixed code." },
  { plate: "Market data", title: "Unknown is never a no.", body: "If a price or an average cannot be read, it says so and does not trade." },
  { plate: "Risk Guard", title: "Limits come before the order.", body: "Risk Guard checks the account first. If it cannot, nothing is sent." },
  { plate: "Your approval", title: "You can be the last step.", body: "In Approval Required, nothing is placed until you approve." },
  { plate: null, title: "One command, one time.", body: "On MetaTrader 5, each command has an account and an expiry. ApexBridge does not run it twice." },
] as const;

const OPEN_MS = 1300;
const STEP_MS = 1150;
/** No plate lit: every statement reads at full strength. */
const NONE = -1;

/**
 * One decision, step by step: the plates part, then light up in turn beside
 * the statement that explains them. It plays once when it comes into view;
 * after that, pointing at a statement lights its plate.
 */
export function Engine() {
  const root = useRef<HTMLDivElement>(null);
  const [active, setActive] = useState<number>(NONE);
  const timers = useRef<number[]>([]);

  const stopPlaying = () => {
    timers.current.forEach((t) => window.clearTimeout(t));
    timers.current = [];
  };

  useEffect(() => {
    const el = root.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    if (el.getBoundingClientRect().top < window.innerHeight * 0.5) return;
    el.dataset.closed = "true";
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      observer.disconnect();
      delete el.dataset.closed;
      timers.current = [...STEPS.map((_, i) => i), NONE].map((step, i) =>
        window.setTimeout(() => setActive(step), OPEN_MS + i * STEP_MS));
    }, { rootMargin: "0px 0px -45% 0px" });
    observer.observe(el);
    return () => { observer.disconnect(); stopPlaying(); };
  }, []);

  return (
    <div className="ld-engine" ref={root} data-active={active === NONE ? undefined : active}>
      <div className="ld-iso" aria-hidden="true">
        <div className="ld-plates">
          {STEPS.map((s, i) => (
            <div key={s.title} className="ld-plate" data-on={i === active || undefined}
              style={{ "--level": 2.5 - i } as CSSProperties}>
              {s.plate ?? (
                <span className="ld-plate-logos">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src="/landing/ctrader.svg" alt="" width={165} height={40} />
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src="/metatrader-5-light.png" alt="" width={392} height={112} />
                </span>
              )}
            </div>
          ))}
        </div>
      </div>
      <ol className="ld-steps" onPointerLeave={() => { if (timers.current.length === 0) setActive(NONE); }}>
        {STEPS.map((s, i) => (
          <li key={s.title} data-on={i === active || undefined}
            onPointerEnter={(e) => {
              if (e.pointerType !== "mouse") return;
              stopPlaying();
              setActive(i);
            }}>
            <h3>{s.title}</h3>
            <p>{s.body}</p>
          </li>
        ))}
      </ol>
    </div>
  );
}
