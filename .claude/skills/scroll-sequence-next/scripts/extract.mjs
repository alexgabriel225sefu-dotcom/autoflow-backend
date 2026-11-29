#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import sharp from "sharp";

const root = resolve(import.meta.dirname, "..");
const inputDir = join(root, "input");
const outDir = join(root, "public", "sequence");
const VIDEO_EXT = /\.(mp4|mov|m4v|webm|mkv)$/i;

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    fps: { type: "string" },
    width: { type: "string", default: "1920" },
    mobile: { type: "string", default: "960" },
    start: { type: "string", default: "0" },
    duration: { type: "string" },
    format: { type: "string", default: "avif" },
    quality: { type: "string" },
    gop: { type: "string", default: "8" },
  },
});

const run = (bin, args) => execFileSync(bin, args, { stdio: ["ignore", "pipe", "pipe"] }).toString();

function findInput() {
  if (positionals[0]) return resolve(positionals[0]);
  const found = existsSync(inputDir)
    ? readdirSync(inputDir).filter((f) => VIDEO_EXT.test(f) && !f.startsWith("."))
    : [];
  if (!found.length) {
    console.error("No video found. Put a file in input/ or pass a path as an argument.");
    process.exit(1);
  }
  return join(inputDir, found[0]);
}

const input = findInput();
const probe = JSON.parse(
  run("ffprobe", [
    "-v", "error", "-select_streams", "v:0",
    "-show_entries", "stream=width,height,r_frame_rate:format=duration",
    "-of", "json", input,
  ]),
);
const stream = probe.streams[0];
const [num, den] = stream.r_frame_rate.split("/").map(Number);
const sourceFps = num / (den || 1);
const fps = Number(values.fps ?? Math.min(30, Math.round(sourceFps)));
const format = values.format === "webp" ? "webp" : "avif";
const quality = Number(values.quality ?? (format === "avif" ? 50 : 72));
const trim = ["-ss", values.start, ...(values.duration ? ["-t", values.duration] : [])];
const gop = Number(values.gop);
const duration = Number(probe.format.duration);

console.log(`Source: ${input}`);
console.log(`       ${stream.width}x${stream.height}, ${sourceFps.toFixed(2)} fps, ${duration.toFixed(2)} s`);

rmSync(outDir, { recursive: true, force: true });

const dirBytes = (dir) =>
  readdirSync(dir)
    .filter((f) => !f.startsWith("."))
    .reduce((sum, f) => sum + statSync(join(dir, f)).size, 0);

async function build(name, maxWidth) {
  const width = Math.min(maxWidth, stream.width) & ~1;
  const filter = `fps=${fps},scale=${width}:-2:flags=lanczos`;
  const framesDir = join(outDir, name);
  mkdirSync(framesDir, { recursive: true });

  const pngDir = mkdtempSync(join(tmpdir(), "scroll-sequence-"));
  run("ffmpeg", [
    "-y", "-v", "error", ...trim, "-i", input, "-an", "-vf", filter,
    "-start_number", "0", join(pngDir, "f_%04d.png"),
  ]);
  const pngs = readdirSync(pngDir).filter((f) => f.endsWith(".png"));
  let next = 0;
  await Promise.all(
    Array.from({ length: 8 }, async () => {
      while (next < pngs.length) {
        const file = pngs[next++];
        const image = sharp(join(pngDir, file));
        const encoded = format === "avif" ? image.avif({ quality, effort: 4 }) : image.webp({ quality, effort: 5 });
        await encoded.toFile(join(framesDir, file.replace(".png", `.${format}`)));
      }
    }),
  );
  rmSync(pngDir, { recursive: true, force: true });

  const video = join(outDir, `${name}.mp4`);
  run("ffmpeg", [
    "-y", "-v", "error", ...trim, "-i", input, "-an",
    "-vf", `${filter}:out_color_matrix=bt709,format=yuv420p`,
    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
    "-c:v", "libx264", "-preset", "slow", "-crf", "20", "-profile:v", "high",
    "-g", String(gop), "-keyint_min", String(gop),
    "-sc_threshold", "0", "-bf", "0", "-movflags", "+faststart", video,
  ]);

  const frames = readdirSync(framesDir).filter((f) => f.endsWith(`.${format}`) && !f.startsWith("."));
  const size = run("ffprobe", [
    "-v", "error", "-select_streams", "v:0", "-count_packets",
    "-show_entries", "stream=width,height,nb_read_packets", "-of", "json", video,
  ]);
  const v = JSON.parse(size).streams[0];
  if (Number(v.nb_read_packets) !== frames.length) {
    console.warn(`Warning: ${frames.length} ${format} frames but ${v.nb_read_packets} in the MP4 (${name}).`);
  }
  return {
    frameCount: frames.length,
    variant: {
      width: v.width,
      height: v.height,
      frames: `/sequence/${name}/f_{i}.${format}`,
      framesBytes: dirBytes(framesDir),
      video: `/sequence/${name}.mp4`,
      videoBytes: statSync(video).size,
    },
  };
}

const desktop = await build("desktop", Number(values.width));
const mobile = await build("mobile", Number(values.mobile));

copyFileSync(join(outDir, "desktop", `f_0000.${format}`), join(outDir, `poster.${format}`));

const manifest = {
  version: Date.now().toString(36),
  frameCount: Math.min(desktop.frameCount, mobile.frameCount),
  fps,
  gop,
  poster: `/sequence/poster.${format}`,
  variants: { desktop: desktop.variant, mobile: mobile.variant },
};
writeFileSync(join(outDir, "manifest.json"), JSON.stringify(manifest, null, 2));

const mb = (bytes) => `${(bytes / 1024 / 1024).toFixed(2)} MB`;
console.log(`\n${manifest.frameCount} frames at ${fps} fps, GOP ${gop}`);
for (const [name, v] of Object.entries(manifest.variants)) {
  console.log(`  ${name.padEnd(7)} ${v.width}x${v.height}  ${format.toUpperCase()}: ${mb(v.framesBytes)}  MP4: ${mb(v.videoBytes)}`);
}
if (manifest.frameCount > 720) {
  console.warn("\nOver 720 frames: shorten the clip or lower --fps, otherwise loading gets heavy.");
}
console.log("\nDone. Start with: npm run dev");
