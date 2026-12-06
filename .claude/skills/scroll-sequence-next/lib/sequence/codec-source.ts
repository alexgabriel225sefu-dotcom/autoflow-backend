import { BlobSource, EncodedPacketSink, Input, MP4 } from "mediabunny";
import { FrameSource } from "./frame-source";
import type { Variant } from "./types";

export class WebCodecsSource extends FrameSource {
  private chunks: EncodedVideoChunk[] = [];
  private gopStarts: number[] = [];
  private indexByTimestamp = new Map<number, number>();
  private decoder: VideoDecoder | null = null;
  private converting: Promise<void>[] = [];
  private pinning = false;
  private queue: number[] = [];
  private busy = false;
  private readyGops = new Set<number>();

  constructor(
    private variant: Variant,
    frameCount: number,
    private version: string,
    private stride: number,
    private maxGops: number,
  ) {
    super(frameCount);
  }

  static get supported() {
    return typeof VideoDecoder !== "undefined";
  }

  async load(onProgress: (loaded: number, total: number) => void) {
    const res = await fetch(`${this.variant.video}?v=${this.version}`);
    if (!res.ok || !res.body) throw new Error(`Video: HTTP ${res.status}`);
    const total = Number(res.headers.get("content-length")) || this.variant.videoBytes;
    const parts: Uint8Array<ArrayBuffer>[] = [];
    let received = 0;
    const reader = res.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parts.push(value);
      received += value.byteLength;
      onProgress(Math.min(received, total), total);
    }

    const input = new Input({ source: new BlobSource(new Blob(parts)), formats: [MP4] });
    const track = await input.getPrimaryVideoTrack();
    const config = await track?.getDecoderConfig();
    if (!track || !config) throw new Error("No decodable video track");
    const { supported } = await VideoDecoder.isConfigSupported(config);
    if (!supported) throw new Error(`Codec not supported: ${config.codec}`);

    for await (const packet of new EncodedPacketSink(track).packets()) {
      const chunk = packet.toEncodedVideoChunk();
      if (packet.type === "key") this.gopStarts.push(this.chunks.length);
      this.indexByTimestamp.set(chunk.timestamp, this.chunks.length);
      this.chunks.push(chunk);
    }
    input.dispose();
    this.frameCount = this.chunks.length;

    this.decoder = new VideoDecoder({
      output: (frame) => this.converting.push(this.keep(frame)),
      error: (error) => console.error("VideoDecoder", error),
    });
    this.decoder.configure({ ...config, optimizeForLatency: true });

    this.pinning = true;
    let nextPin = 0;
    for (const start of this.gopStarts) {
      if (start < nextPin) continue;
      this.decoder.decode(this.chunks[start]);
      nextPin = start + this.stride;
    }
    await this.drain();
    this.pinning = false;
  }

  request(index: number, direction: 1 | -1) {
    this.center = index;
    const gop = this.gopOf(index);
    this.queue = [gop, gop + direction, gop - direction, gop + 2 * direction].filter(
      (g) => g >= 0 && g < this.gopStarts.length && !this.readyGops.has(g),
    );
    void this.pump();
  }

  private gopOf(index: number) {
    let lo = 0;
    let hi = this.gopStarts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (this.gopStarts[mid] <= index) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  }

  private async pump() {
    if (this.busy || !this.decoder) return;
    this.busy = true;
    try {
      while (this.queue.length && !this.disposed) {
        const gop = this.queue.shift()!;
        if (this.readyGops.has(gop)) continue;
        const end = this.gopStarts[gop + 1] ?? this.frameCount;
        for (let i = this.gopStarts[gop]; i < end; i++) this.decoder.decode(this.chunks[i]);
        await this.drain();
        this.readyGops.add(gop);
        this.evict();
      }
    } catch (error) {
      if (!this.disposed) console.error("VideoDecoder", error);
    } finally {
      this.busy = false;
    }
  }

  private async drain() {
    await this.decoder!.flush();
    await Promise.all(this.converting.splice(0));
  }

  private async keep(frame: VideoFrame) {
    const index = this.indexByTimestamp.get(frame.timestamp);
    if (index === undefined) return frame.close();
    try {
      const bitmap = await createImageBitmap(frame);
      frame.close();
      this.store(index, bitmap, this.pinning);
    } catch {
      this.store(index, frame, this.pinning);
    }
  }

  private evict() {
    const current = this.gopOf(this.center);
    while (this.readyGops.size > this.maxGops) {
      let farthest = -1;
      for (const g of this.readyGops) {
        if (farthest < 0 || Math.abs(g - current) > Math.abs(farthest - current)) farthest = g;
      }
      const end = this.gopStarts[farthest + 1] ?? this.frameCount;
      for (let i = this.gopStarts[farthest]; i < end; i++) this.drop(i);
      this.readyGops.delete(farthest);
    }
  }

  dispose() {
    super.dispose();
    this.queue = [];
    if (this.decoder?.state !== "closed") this.decoder?.close();
  }
}
