import { describe, expect, it } from "vitest";
import { buildParticles, DESKTOP_POINTS, PHONE_POINTS, type Raster } from "./particle-shapes";
import { layoutFor, levelLines, LOOP_SECONDS, momentAt, SHAPE } from "./particle-timeline";

const raster = (width: number, height: number): Raster => ({
  width, height, pixels: [[0, 0, 1], [width - 1, height - 1, 0.5], [width / 2, height / 2, 1]],
});

describe("the hero's points of light", () => {
  const data = buildParticles(raster(1200, 520), raster(522, 456), true);

  it("is the same picture for every visitor, with fewer points on a phone", () => {
    const again = buildParticles(raster(1200, 520), raster(522, 456), true);
    expect(data.count).toBe(PHONE_POINTS);
    expect(PHONE_POINTS).toBeLessThan(DESKTOP_POINTS);
    expect(Array.from(again.chart.slice(0, 400))).toEqual(Array.from(data.chart.slice(0, 400)));
  });

  it("holds only finite numbers, and every shape stays in view", () => {
    for (const shape of [data.sentence, data.chart, data.mark, data.cloud, data.random]) {
      expect(shape.every(Number.isFinite)).toBe(true);
    }
    for (let i = 0; i < data.count; i++) {
      expect(Math.abs(data.chart[i * 4])).toBeLessThan(1.4);
      expect(Math.abs(data.chart[i * 4 + 1])).toBeLessThan(1.4);
    }
  });

  it("the made-up chart ends between its stop and its target, so it shows no win", () => {
    const desktop = buildParticles(raster(1200, 520), raster(522, 456), false);
    for (let i = 0; i < desktop.count; i++) {
      if (desktop.random[i * 3 + 2] < 0.95) continue;
      expect(Math.abs(desktop.chart[i * 4 + 1])).toBeLessThan(0.8);
    }
  });
});

describe("the hero's timeline", () => {
  it("goes cloud, sentence, chart, mark and back, with no gap", () => {
    const ends = [1, 3, 5, 8, 10.5, 12.5, 14].map((t) => momentAt(t).end);
    expect(ends).toEqual([
      SHAPE.sentence, SHAPE.sentence, SHAPE.chart, SHAPE.chart, SHAPE.mark, SHAPE.mark, SHAPE.cloud,
    ]);
    for (let t = 0; t < LOOP_SECONDS; t += 0.05) {
      const m = momentAt(t);
      expect(m.progress).toBeGreaterThanOrEqual(0);
      expect(m.progress).toBeLessThanOrEqual(1);
    }
    expect(momentAt(LOOP_SECONDS + 1)).toEqual(momentAt(1));
  });

  it("shows stop and target only while the chart stands", () => {
    expect(momentAt(3).levels).toBe(0);
    expect(momentAt(8.5).levels).toBe(1);
    expect(momentAt(12).levels).toBe(0);
  });

  it("puts the target above the stop, and both inside the screen", () => {
    for (const [w, h] of [[1440, 900], [390, 844], [820, 1180]] as const) {
      const [target, stop] = levelLines(momentAt(9), layoutFor(w, h));
      expect(target.labelY).toBeLessThan(stop.labelY);
      for (const line of [target, stop]) {
        expect(line.labelX).toBeGreaterThan(0);
        expect(line.labelX).toBeLessThan(w - 40);
        expect(line.labelY).toBeLessThan(h);
      }
    }
  });
});
