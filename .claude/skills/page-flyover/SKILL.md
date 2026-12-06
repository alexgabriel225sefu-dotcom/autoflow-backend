---
name: page-flyover
description: Render a ~15 s 3D fly-over film (MP4, optional sound) of a landing page with Playwright + WebGL + ffmpeg. Use only when the owner asks for a marketing video of a page; demo content only, no profit claims.
---

# page-flyover

Standalone Node tool (see README.md in this folder). Captures a public URL with
Playwright, then renders a WebGL2 fly-over to `out/<name>.mp4`.

Run from inside this folder after `npm install` (needs ffmpeg and Chromium):

    node flyover.mjs <url> --brand Name --line1 "Headline." --stills-only   # preview first
    node flyover.mjs <url> --format 16:9 --duration 15 --style calm --no-sound

Rules for this repo:
- Output is a video asset, not site code. Do not change web/ from this skill.
- Copy shown in the film must be demo-safe: no profit claims, no invented numbers.
- ANTHROPIC_API_KEY is only read from the environment (copy.mjs); never store it.
- Music in `music/` is Pixabay-licensed (see music/library.json); `assets/rezerva-mark.png`
  and `sites/jukave.json` belong to a third-party sample, do not reuse them for Apex4Traders.
- Provenance: shared by the owner as page-flyover.zip; no LICENSE file shipped.
