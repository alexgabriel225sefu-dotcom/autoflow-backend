---
name: scroll-sequence-next
description: Apple-style scroll-driven frame animation for Next.js (GSAP ScrollTrigger, canvas, WebCodecs with AVIF-frame fallback) plus an ffmpeg extract script. Use only when the owner approves a scroll-sequence section; demo content only.
---

# scroll-sequence-next

Reference Next.js project (see README.md and AGENTS.md here). To reuse in another app copy
`components/ScrollSequence.tsx`, `lib/sequence/` and `scripts/extract.mjs`, and add
`gsap`, `mediabunny`, `sharp`. Frames come from `npm run extract -- <video>` (needs ffmpeg).

Rules for this repo:
- The 600 demo AVIF frames and MP4s from the zip (about 9.6 MB, AirPods clip) were NOT
  installed; they are gitignored in this pack. Generate our own from our own footage.
- Keep `captions` defined outside the component; keep sequences under 720 frames.
- Any integration must add a prefers-reduced-motion fallback (static poster) and must not
  load frames before the section is near the viewport. Not provided by the pack as shipped.
- Do not change the existing site design without the owner's explicit go-ahead.
- Provenance: shared by the owner as scroll-sequence-next.zip; no LICENSE file shipped.
