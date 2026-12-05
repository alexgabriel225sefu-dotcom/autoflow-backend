# Scroll Sequence

A Next.js demo that turns a video into an Apple-style, scroll-driven animation. Built with Next.js 16, GSAP ScrollTrigger, canvas and WebCodecs.

## Getting started

You need `ffmpeg` and `ffprobe` (`brew install ffmpeg`).

```bash
npm install
# put a video (mp4, mov, webm) in input/
npm run extract
npm run dev
```

## Commands

- `npm run extract -- [video] [--start 0] [--duration 10] [--fps 60] [--format avif|webp] [--quality 50] [--width 1920] [--mobile 960] [--gop 8]`: video from `input/` → `public/sequence/`. Without `--duration` the whole clip is used; without `--fps` the source rate is used, capped at 30.
- `npm run dev`: development server.
- `npm run typecheck`, `npm run build`: the only automated checks. There are no tests and no ESLint.
- `npm run sample`: writes a synthetic test clip to `input/`.

## Structure

- `scripts/extract.mjs`: ffmpeg writes PNGs and `sharp` encodes them as AVIF or WebP (many ffmpeg builds ship without `libwebp`). Outputs two variants (`desktop`, `mobile`), one MP4 per variant, a `poster` and `manifest.json`.
- `lib/sequence/frame-source.ts`: base class. Holds a cache of decoded frames and returns the nearest available one.
- `lib/sequence/image-source.ts`: "frames" mode. One file per frame, downloaded coarse to fine, decoded with `createImageBitmap`.
- `lib/sequence/codec-source.ts`: WebCodecs mode. One MP4 demuxed with `mediabunny`, decoded one group of frames at a time with `VideoDecoder`.
- `components/ScrollSequence.tsx`: sticky canvas + GSAP ScrollTrigger. Picks the source, draws, animates the captions.
- `components/Demo.tsx`: captions and settings for the current demo.
- `app/page.tsx`: reads the manifest and adds the black closing section.

## Modes

| | Frames | WebCodecs |
|---|---|---|
| Download | one AVIF/WebP per frame | a single MP4 |
| Decoder | the image decoder | `VideoDecoder`, usually hardware |
| Support | every browser | browsers with `VideoDecoder` only |

`mode="auto"` (the default) picks WebCodecs when `VideoDecoder` exists and falls back to frames if loading fails. The demo only uses `auto`.

ScrollTrigger animates a frame index with `scrub`; the canvas redraws only when the index changes, once per `requestAnimationFrame`. Below 768px wide the `mobile` variant is used.

## Usage

```tsx
<ScrollSequence
  manifest={manifest}
  scrollVh={700}
  scrub={0.4}
  fit="cover"             // or "contain", for clips that must not be cropped
  tone="light"            // white stage with dark text; "dark" is the default
  captionPlacement="side" // captions beside the subject on wide screens; "bottom" is the default
  captions={CAPTIONS}     // { from, to, title, body? }, with from/to between 0 and 1
  // hud                  // debug panel: mode, current frame, frames in memory
/>
```

To use it in another project, copy `components/ScrollSequence.tsx`, `lib/sequence/` and `scripts/extract.mjs`, and install `gsap`, `mediabunny` and `sharp`.

## Rules to keep

- **Memory:** never keep every frame decoded (1920x1080 ≈ 8 MB per frame). What stays is a fixed set of about 24 frames plus a window around the scroll position: 32 frames in frames mode, 6 groups in WebCodecs, fewer on mobile.
- **MP4:** short GOP (`-g 8`), no B-frames (`-bf 0`) and BT.709 tags. The code assumes decode order equals display order; without the tags, colours differ from the image frames.
- **Frame count:** the images and the MP4 must have the same number of frames; the script warns if they don't. Keep a sequence under 720 frames.
- **`VideoFrame`:** converted to `ImageBitmap` and closed right away. Frames left open stall the decoder.
- **`captions`:** define the array outside the component. The effect in `ScrollSequence` restarts on every new reference.
- **Caching:** URLs under `public/sequence` carry `?v=<manifest.version>` and an `immutable` header. Change those files only by running a new extract.

## Gotchas

- **exFAT drives:** `._*` files appear (ignore them in listings), and Turbopack's on-disk cache is disabled in `next.config.ts`. After a crash: `rm -rf .next`. On APFS you can delete those two config lines.
- **Hidden tabs:** `requestAnimationFrame` stops or runs at 1 fps, so the canvas stays empty. Judge smoothness only in a visible tab.
- **Git:** `public/sequence` and `input/*` are in `.gitignore`. After cloning, run `npm run extract`.

## Current state

- The archive ships with frames already extracted in `public/sequence` (600 AVIF frames plus the MP4s), so the demo runs right after `npm install` and `npm run dev`. The source video is not included. For your own clip: put it in `input/` and run `npm run extract`, which replaces the frames.
- The captions in `components/Demo.tsx` are in Romanian and written for a 10-second AirPods clip; change them and match `from`/`to` to your clip.
- Untested: the automatic fallback from WebCodecs to frames, Safari, Firefox, the mobile layout.
