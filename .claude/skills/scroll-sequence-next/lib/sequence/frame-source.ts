import type { Frame } from "./types";

export abstract class FrameSource {
  readonly cache = new Map<number, Frame>();
  protected pinned = new Set<number>();
  protected center = 0;
  protected disposed = false;
  onFrame: (index: number) => void = () => {};

  constructor(public frameCount: number) {}

  abstract load(onProgress: (loaded: number, total: number) => void): Promise<void>;

  abstract request(index: number, direction: 1 | -1): void;

  nearest(index: number): number {
    for (let d = 0; d < this.frameCount; d++) {
      if (this.cache.has(index - d)) return index - d;
      if (this.cache.has(index + d)) return index + d;
    }
    return -1;
  }

  protected store(index: number, frame: Frame, pin = false) {
    if (this.disposed || this.cache.has(index)) {
      frame.close();
      return;
    }
    this.cache.set(index, frame);
    if (pin) this.pinned.add(index);
    this.onFrame(index);
  }

  protected drop(index: number) {
    if (this.pinned.has(index)) return;
    this.cache.get(index)?.close();
    this.cache.delete(index);
  }

  dispose() {
    this.disposed = true;
    for (const frame of this.cache.values()) frame.close();
    this.cache.clear();
  }
}
