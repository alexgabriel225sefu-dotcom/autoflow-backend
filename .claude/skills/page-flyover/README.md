# page-flyover

3D fly-over film (1440x1152, 60 fps, ~14.5 s) of any landing page.

```
node flyover.mjs <url> [--brand Name] [--logo logo.png] [--line1 "Headline."] [--tail "Second line."] [--track music.mp3]
                       [--stills-only] [--site sites/x.json] [--name slug] [--workers 1] [--max-sub 16] [--hw] [--recapture]
```

New flags: `--format 5:4|16:9|9:16|1:1|4:5`, `--duration 10..30`, `--style calm|default|energetic`, `--quality 720|1080|1440` (short side, default 720), `--fps 24|30|60` (default 30), `--music <id>` (built-in library), `--track music.mp3`, `--no-sound`.

**Music library** (`music/library.json`, Pixabay Content License, free for commercial use, no attribution; all 3 are registered in YouTube Content ID, so an automatic claim is possible and can be disputed with the license): Pulse, Momentum, Clean Lines. `node music-demos.mjs <scene> <video.mp4> '<cfg json>' music/*.mp3` lays each track over an existing render for comparison.

**Local app (chat):** `node editor.mjs` → http://localhost:5178. A chat built with assistant-ui (`chat/`, Vite + React): the input bar has the video settings (format, length, camera, sound — a change after capture refreshes the preview) and a **+** menu (logo, music track, headline, second line, brand). Paste a link → capture + 5-frame preview; you can also say things like *vertical*, *15 seconds*, *calm*, *headline: …*, *tail: …*, *brand: …*, *no sound*, attach a logo image or a music track, and *render*. Behind it runs a subtle WebGL ASCII field (`chat/src/ascii-bg.tsx`): drifting noise as glyphs, a cursor wake, faint over the reading column, a bit livelier while a job runs, still under reduced motion. No language model involved: `chat/src/flyover.ts` parses the message locally and drives the jobs. After editing `chat/src`, rebuild with `cd chat && npm run build`.

Outputs `out/<name>.mp4` and `out/<name>-stills/contact-sheet.jpg`. Defaults: brand = og:site_name / title, line1 = the page's h1, logo = site icon.

## Pipeline
1. **capture.mjs** — Playwright at 1440x900 (DPR 2, or 1.5 above 10k px). Freezes reveal animations at their final state, unpins sticky/fixed sections, gridifies horizontal tracks/carousels, hides cookie banners, skip links and floating widgets, waits for fonts/images. Detects lifting pieces by role (`photo`, `cta`, `card`, `testimonial`) and landmarks (`hero`, `introTitle` = first h2 after the hero, `footer`), writes `scenes/<name>/scene.json` + 4096-px page chunks + one transparent PNG per piece.
2. **film.html** — WebGL2 renderer; every frame is `seek(t)`. Piece motion comes from role + zone (`hero`/`intro`/`body`); floor/haze/end-card colours from the page background (dark pages get a dark floor). Long pages: glide speed capped at `maxCruise` (1000 px/s) by stretching the cruise, up to `maxDur` 20 s. End card is drawn with Canvas2D into a texture (no DOM).
3. **render.mjs** — the page renders frames itself, packs them to yuv420p on the GPU and streams them over a WebSocket into ffmpeg (libx264 slow/crf14, or `--hw` VideoToolbox). Motion-blur subframes adapt to screen motion (1 when static, up to 16). `WORKERS=n` splits the range (little gain on one GPU).

## Added in v2
- **Draw order** is fixed per scene (`rankPieces` in film.html): final lift, then nearer the camera. Overlapping pieces can't cross in height, so cards never swap over each other.
- **Capture**: real Chrome when installed (plays H.264 `<video>`; frames frozen, poster fallback), GPU for WebGL canvases, eager iframes, `content-visibility` forced visible, slide carousels (swiper/slick/embla/…) laid out with every slide visible. Brand accent (button fills), page language, hero CTA text and headings go into `scene.json.meta`.
- **End-card copy** (`copy.mjs`): page h1 + hero CTA, cleaned (letter-spaced/ALL-CAPS text fixed), in the page's language. With `ANTHROPIC_API_KEY` set, Claude writes it instead (`claude-opus-5-5`, structured output), falling back to the heuristics on any error.
- **Formats/styles/durations**: layout of the end card per aspect (portrait stacks and wraps the title), tilt capped for tall frames, DOF scaled to the frame. Shorter durations compress the whole timeline; longer ones stretch the cruise and hold the end card.
- **Sound** (`sound.mjs`): synthesized, nothing to license — whoosh bed from the camera's speed + zoom, ticks on lifts, swells on the rise/dive, hit on the end card, word clicks. `--track`: beat grid (onset autocorrelation + snapped regression), offset so a downbeat lands on the hit, ducked under the effects. Loudness-normalised (-14 LUFS with music, -16 without).

## Editing a scene
`scenes/<name>/scene.json` is plain JSON: change a piece's `role`, delete pieces, set `"off": true` to keep a piece flat, or add `"fx": {"z0":4,"z1":120,"a1":40,"win":[1.4,2.6]}` (lift height from→to, tilt in degrees, time window). Re-run without `--recapture` to render from the edited scene.

Per-site overrides: `sites/<x>.json` with `match` (hostname), `css`, `exclude` (selectors to hide), `pieces` (`{sel, pick|idx, id, role, fx}`), `replacePieces`, `landmarks.introTitle`, `maxPieces`, `scene` (keys merged into scene.json). See `sites/jukave.json`.

## QA
- `SCENE=scenes/<name> node stills.mjs 0 1.6 2.5 5 6.5 9.3 11` (env `SUB`, `OUT`)
- `SCENE=scenes/<name> python3 flowcheck.py out/<name>.mp4` — page speed must not dip during the cruise, flight must never zoom in.
