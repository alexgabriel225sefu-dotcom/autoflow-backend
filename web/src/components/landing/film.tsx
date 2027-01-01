"use client";

import { useEffect, useState } from "react";
import { Play } from "lucide-react";

/**
 * The 90-second film. Nothing downloads until somebody presses play, here or
 * on any link to #watch.
 */
export function Film() {
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      const target = e.target instanceof Element ? e.target : null;
      if (target?.closest('a[href="#watch"]')) setPlaying(true);
    };
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, []);

  return (
    <>
      <div className="ld-film" data-reveal data-playing={playing ? "true" : undefined}>
        {playing ? (
          <video
            src="/video/apex4traders-film.mp4"
            poster="/landing/film-poster.webp"
            controls
            autoPlay
            playsInline
            aria-label="Film: the whole platform in 90 seconds"
          />
        ) : (
          <button type="button" onClick={() => setPlaying(true)} aria-label="Play the 90-second film">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/landing/film-poster.webp" alt="" width={1920} height={1080} loading="lazy" />
            <span className="ld-play"><Play size={38} fill="currentColor" aria-hidden /></span>
          </button>
        )}
      </div>
      <p className="ld-note">Demo account and simulated data. Narrated by an AI-generated voice.</p>
    </>
  );
}
