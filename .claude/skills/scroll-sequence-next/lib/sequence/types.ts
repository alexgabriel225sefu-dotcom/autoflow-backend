export type Variant = {
  width: number;
  height: number;
  frames: string;
  framesBytes: number;
  video: string;
  videoBytes: number;
};

export type Manifest = {
  version: string;
  frameCount: number;
  fps: number;
  gop: number;
  poster: string;
  variants: { desktop: Variant; mobile: Variant };
};

export type Mode = "frames" | "webcodecs";

export type Frame = ImageBitmap | VideoFrame;
