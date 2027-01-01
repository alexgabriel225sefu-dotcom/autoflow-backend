/**
 * What the hero animation shows at a given second. Pure functions of time.
 */

export const LOOP_SECONDS = 15;
/** A moment when the sentence is complete: the still used without motion. */
export const STILL_SECONDS = 2.9;

export const SHAPE = { cloud: 0, sentence: 1, chart: 2, mark: 3 } as const;
export type ShapeId = (typeof SHAPE)[keyof typeof SHAPE];

interface Segment {
  readonly from: number;
  readonly to: number;
  readonly start: ShapeId;
  readonly end: ShapeId;
}

const SEGMENTS: readonly Segment[] = [
  { from: 0, to: 1.9, start: SHAPE.cloud, end: SHAPE.sentence },
  { from: 1.9, to: 3.9, start: SHAPE.sentence, end: SHAPE.sentence },
  { from: 3.9, to: 6.1, start: SHAPE.sentence, end: SHAPE.chart },
  { from: 6.1, to: 9.6, start: SHAPE.chart, end: SHAPE.chart },
  { from: 9.6, to: 11.7, start: SHAPE.chart, end: SHAPE.mark },
  { from: 11.7, to: 13.5, start: SHAPE.mark, end: SHAPE.mark },
  { from: 13.5, to: LOOP_SECONDS, start: SHAPE.mark, end: SHAPE.cloud },
];

export const clamp01 = (x: number) => Math.max(0, Math.min(1, x));

export const easeInOut = (x: number) => {
  const v = clamp01(x);
  return v < 0.5 ? 4 * v ** 3 : 1 - (-2 * v + 2) ** 3 / 2;
};

export function yawOf(shape: ShapeId, t: number): number {
  if (shape === SHAPE.chart) return -0.62 + 0.05 * (t - 6);
  if (shape === SHAPE.mark) return 0.42 * Math.sin((t - 12.6) * 0.9);
  if (shape === SHAPE.sentence) return -0.16 + 0.05 * Math.sin(t);
  return 0;
}

export interface Moment {
  /** Seconds into the loop. */
  readonly time: number;
  readonly start: ShapeId;
  readonly end: ShapeId;
  readonly progress: number;
  readonly startYaw: number;
  readonly endYaw: number;
  /** Opacity of the stop and target lines. */
  readonly levels: number;
}

export function momentAt(seconds: number): Moment {
  const time = ((seconds % LOOP_SECONDS) + LOOP_SECONDS) % LOOP_SECONDS;
  const s = SEGMENTS.find((x) => time < x.to) ?? SEGMENTS[SEGMENTS.length - 1];
  return {
    time,
    start: s.start,
    end: s.end,
    progress: (time - s.from) / (s.to - s.from),
    startYaw: yawOf(s.start, time),
    endYaw: yawOf(s.end, time),
    levels: clamp01((time - 6.3) / 0.8) * clamp01((9.7 - time) / 0.5),
  };
}

export interface Layout {
  readonly phone: boolean;
  readonly centreX: number;
  readonly centreY: number;
  readonly scale: number;
}

export const PHONE_MAX_WIDTH = 800;

export function layoutFor(width: number, height: number): Layout {
  const phone = width <= PHONE_MAX_WIDTH;
  return phone
    ? { phone, centreX: width * 0.5, centreY: height * 0.77, scale: Math.min(width, 520) * 0.345 }
    : { phone, centreX: width * 0.742, centreY: height * 0.5, scale: width * 0.205 };
}

const CAMERA = 2.9;

export interface LevelLine {
  readonly label: "Target" | "Stop";
  /** Dash positions in CSS pixels: x, y, size. */
  readonly dashes: readonly (readonly [number, number, number])[];
  readonly labelX: number;
  readonly labelY: number;
  readonly labelScale: number;
  readonly labelOpacity: number;
}

/** The stop and target lines drawn beside the chart, projected to pixels. */
export function levelLines(m: Moment, layout: Layout): LevelLine[] {
  const yaw = yawOf(SHAPE.chart, m.time);
  const project = (x: number, y: number) => {
    const depth = CAMERA / (CAMERA - x * Math.sin(yaw));
    return [
      layout.centreX + x * Math.cos(yaw) * layout.scale * depth,
      layout.centreY + y * layout.scale * depth,
      depth,
    ] as const;
  };
  return (["Target", "Stop"] as const).map((label, row) => {
    const y = row === 0 ? -0.8 : 0.8;
    const drawn = easeInOut(m.time - 6.4 - row * 0.3);
    const dashes: [number, number, number][] = [];
    for (let i = 0; i < 175 * drawn; i++) {
      if (i % 7 > 3) continue;
      const [px, py, depth] = project(0.05 + (i / 175) * 1.1, y);
      dashes.push([px, py, 1.7 * depth ** 1.4]);
    }
    const [labelX, labelY, labelScale] = project(1.19, y);
    return { label, dashes, labelX, labelY, labelScale, labelOpacity: m.levels * drawn };
  });
}
