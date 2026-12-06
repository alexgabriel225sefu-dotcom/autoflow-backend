import { FrameSource } from "./frame-source";
import type { Variant } from "./types";

const FETCH_CONCURRENCY = 6;
const DECODE_CONCURRENCY = 4;
const AHEAD = 8;
const BEHIND = 3;

function coarseToFine(count: number, stride: number) {
  const order: number[] = [];
  const seen = new Set<number>();
  for (let s = stride; s >= 1; s = Math.floor(s / 2)) {
    for (let i = 0; i < count; i += s) {
      if (!seen.has(i)) {
        seen.add(i);
        order.push(i);
      }
    }
  }
  return order;
}

async function pool<T>(items: T[], size: number, worker: (item: T) => Promise<void>) {
  let next = 0;
  await Promise.all(
    Array.from({ length: size }, async () => {
      while (next < items.length) await worker(items[next++]);
    }),
  );
}

export class ImageSequenceSource extends FrameSource {
  private blobs: (Blob | undefined)[] = [];
  private decoding = new Set<number>();
  private direction: 1 | -1 = 1;

  constructor(
    private variant: Variant,
    frameCount: number,
    private version: string,
    private stride: number,
    private maxCached: number,
  ) {
    super(frameCount);
  }

  private url(index: number) {
    return `${this.variant.frames.replace("{i}", String(index).padStart(4, "0"))}?v=${this.version}`;
  }

  async load(onProgress: (loaded: number, total: number) => void) {
    const order = coarseToFine(this.frameCount, this.stride);
    const coarse = Math.ceil(this.frameCount / this.stride);
    let loaded = 0;

    const fetchFrame = async (index: number) => {
      if (this.disposed) return;
      const res = await fetch(this.url(index));
      if (!res.ok) throw new Error(`Frame ${index}: HTTP ${res.status}`);
      this.blobs[index] = await res.blob();
      onProgress(++loaded, this.frameCount);
      if (index % this.stride === 0) await this.decode(index, true);
      else if (Math.abs(index - this.center) <= AHEAD) this.request(this.center, this.direction);
    };

    await pool(order.slice(0, coarse), FETCH_CONCURRENCY, fetchFrame);
    pool(order.slice(coarse), FETCH_CONCURRENCY, fetchFrame).catch(console.error);
  }

  request(index: number, direction: 1 | -1) {
    this.center = index;
    this.direction = direction;
    const wanted = [index];
    for (let k = 1; k <= AHEAD; k++) wanted.push(index + k * direction);
    for (let k = 1; k <= BEHIND; k++) wanted.push(index - k * direction);

    for (const i of wanted) {
      if (this.decoding.size >= DECODE_CONCURRENCY) break;
      if (!this.blobs[i] || this.cache.has(i) || this.decoding.has(i)) continue;
      void this.decode(i, false);
    }
  }

  private async decode(index: number, pin: boolean) {
    this.decoding.add(index);
    try {
      const bitmap = await createImageBitmap(this.blobs[index]!);
      this.store(index, bitmap, pin);
      this.evict();
    } finally {
      this.decoding.delete(index);
    }
    if (!pin && !this.disposed) this.request(this.center, this.direction);
  }

  private evict() {
    while (this.cache.size - this.pinned.size > this.maxCached) {
      let farthest = -1;
      let distance = -1;
      for (const index of this.cache.keys()) {
        const d = Math.abs(index - this.center);
        if (!this.pinned.has(index) && d > distance) {
          farthest = index;
          distance = d;
        }
      }
      this.drop(farthest);
    }
  }
}
