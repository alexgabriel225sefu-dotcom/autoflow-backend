/**
 * The three shapes the hero's points of light move between: a sentence, a
 * price chart and the brand mark. Pure data, no drawing, so it can be tested.
 *
 * The random source is seeded: every visitor sees the same chart, and it is a
 * made-up one. It ends between its stop and its target on purpose. A chart
 * that ended in profit would be a promise.
 */

/** A pixel of a rasterised shape: x, y, brightness 0..1. */
export type Pixel = readonly [number, number, number];

export interface Raster {
  readonly width: number;
  readonly height: number;
  readonly pixels: readonly Pixel[];
}

export interface ParticleData {
  readonly count: number;
  /** x, y, z, brightness for each point, one array per shape. */
  readonly sentence: Float32Array;
  readonly chart: Float32Array;
  readonly mark: Float32Array;
  /** x, y, z of the loose cloud, plus one random number. */
  readonly cloud: Float32Array;
  /** Two random numbers and the candle's place in the chart, 0..1. */
  readonly random: Float32Array;
}

const CANDLE_MOVES = [
  0.14, -0.1, 0.2, 0.15, -0.12, 0.17, -0.2, -0.16, 0.1, -0.22, -0.15, 0.09, -0.18,
  -0.13, 0.16, -0.12, 0.19, 0.14, -0.1, 0.17, -0.15, 0.11, -0.13, 0.16, -0.08,
] as const;

export const DESKTOP_POINTS = 34000;
export const PHONE_POINTS = 12000;
const DESKTOP_CANDLES = 25;
const PHONE_CANDLES = 17;

export function seededRandom(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state * 16807) % 2147483647;
    return state / 2147483647;
  };
}

interface Candle {
  readonly open: number;
  readonly close: number;
  readonly high: number;
  readonly low: number;
}

function buildCandles(count: number, random: () => number): Candle[] {
  const candles: Candle[] = [];
  let price = 0.1;
  for (let i = 0; i < count; i++) {
    const open = price;
    const close = open + CANDLE_MOVES[i % CANDLE_MOVES.length];
    const high = Math.max(open, close) + 0.03 + random() * 0.1;
    const low = Math.min(open, close) - 0.03 - random() * 0.1;
    candles.push({ open, close, high, low });
    price = close;
  }
  return candles;
}

/** One point of one candle: solid when it closed up, an outline when down. */
function candlePoint(
  candle: Candle,
  centre: number,
  slot: number,
  random: () => number,
): [number, number, number, number] {
  const up = candle.close >= candle.open;
  const depth = (random() - 0.5) * slot * 0.62;
  if (random() < 0.13) {
    const x = centre + (random() - 0.5) * 0.006;
    return [x, candle.low + (candle.high - candle.low) * random(), depth * 0.1, up ? 1 : 0.62];
  }
  const bottom = Math.min(candle.open, candle.close);
  const top = Math.max(candle.open, candle.close);
  const edge = random();
  let x = centre + (random() - 0.5) * slot * 0.62;
  let y = bottom + (top - bottom) * random();
  let light = 1;
  if (!up) {
    if (edge < 0.55) x = centre + (random() < 0.5 ? -1 : 1) * slot * 0.31;
    else if (edge < 0.85) y = random() < 0.5 ? bottom : top;
    else light = 0.3;
  }
  return [x, y, depth, (up ? 1 : 0.62) * light];
}

const pick = <T,>(list: readonly T[], random: () => number): T =>
  list[Math.floor(random() * list.length)];

export function buildParticles(sentence: Raster, mark: Raster, phone: boolean): ParticleData {
  const random = seededRandom(7);
  const count = phone ? PHONE_POINTS : DESKTOP_POINTS;
  const candleCount = phone ? PHONE_CANDLES : DESKTOP_CANDLES;
  const candles = buildCandles(candleCount, random);
  const middle =
    (Math.max(...candles.map((c) => c.high)) + Math.min(...candles.map((c) => c.low))) / 2;
  const slot = 2.5 / candleCount;
  const data: ParticleData = {
    count,
    sentence: new Float32Array(count * 4),
    chart: new Float32Array(count * 4),
    mark: new Float32Array(count * 4),
    cloud: new Float32Array(count * 4),
    random: new Float32Array(count * 3),
  };
  const half = sentence.width / 2;
  const markHalf = mark.width / 2;

  for (let i = 0; i < count; i++) {
    const word = pick(sentence.pixels, random);
    data.sentence.set([
      ((word[0] + random() - half) / half) * 1.22,
      ((word[1] + random() - sentence.height / 2) / half) * 1.22,
      (random() - 0.5) * 0.03,
      0.35 + 0.65 * word[2],
    ], i * 4);

    const index = Math.floor(random() * candleCount);
    const [x, y, z, light] = candlePoint(
      candles[index], -1.25 + (index + 0.5) * slot, slot, random);
    data.chart.set([x, -(y - middle) * 1.25, z, light], i * 4);

    const logo = pick(mark.pixels, random);
    data.mark.set([
      ((logo[0] + random() - markHalf) / markHalf) * 1.02,
      ((logo[1] + random() - mark.height / 2) / markHalf) * 1.02,
      (random() - 0.5) * 0.14,
      1,
    ], i * 4);

    const angle = random() * Math.PI * 2;
    const tilt = Math.acos(2 * random() - 1);
    const radius = 1.1 + random() * 1.5;
    data.cloud.set([
      radius * Math.sin(tilt) * Math.cos(angle),
      radius * Math.sin(tilt) * Math.sin(angle) * 0.7,
      radius * Math.cos(tilt),
      random(),
    ], i * 4);
    data.random.set([random(), random(), index / candleCount], i * 3);
  }
  return data;
}
