import { Play } from "lucide-react";
import { HeroCanvas } from "./hero-canvas";
import { OPENING_SCRIPT } from "./opening-script";
import { CTA, SiteHeader } from "./site-header";

const HEADLINE = "Trade by rules you can read.";

/** One half of the doors: half of the mark and a line of light on its edge. */
function Door({ side }: { side: "top" | "bottom" }) {
  return (
    <div className={`ld-door ld-door-${side}`}>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src="/landing/mark.webp" alt="" width={174} height={152} />
      <i />
    </div>
  );
}

export function Opening() {
  return (
    <>
      <script dangerouslySetInnerHTML={{ __html: OPENING_SCRIPT }} />
      <div className="ld-opening" aria-hidden="true">
        <Door side="top" />
        <Door side="bottom" />
        <div className="ld-opening-glow" />
      </div>
    </>
  );
}

export function Hero() {
  return (
    <div className="ld-hero">
      <HeroCanvas />
      <div className="ld-wrap">
        <SiteHeader onLanding />
        <div className="ld-hero-copy">
          <h1>
            {HEADLINE.split(" ").map((word, i) => (
              <span key={word}>
                {i > 0 ? " " : null}
                <span className="ld-word">
                  <span style={{ animationDelay: `${1.75 + i * 0.07}s` }}>{word}</span>
                </span>
              </span>
            ))}
          </h1>
          <p>Write your plan in plain words. Test it on a demo account. Stop it whenever you like.</p>
          <div className="ld-row">
            <a className="ld-btn" href="/signup">{CTA}</a>
            <a className="ld-btn ld-btn-ghost" href="#watch">
              <Play size={15} fill="currentColor" aria-hidden />
              Watch the film
            </a>
          </div>
        </div>
      </div>
      <div className="ld-hero-fade" />
    </div>
  );
}
