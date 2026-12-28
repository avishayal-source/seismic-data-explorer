import { describe, expect, it } from "vitest";
import type { Dataset } from "./api";
import { estimateSamples, formatBytes, fullSelection, initialSelection, selectionError, timeAt, toQuery } from "./explore";

const dataset = {
  start_time: "2026-01-01T00:00:00.000250Z",
  end_time: "2026-01-01T00:00:09.990250Z",
  sampling_frequency_hz: 100,
  n_samples: 1000,
  n_channels: 10,
  channel_spacing_m: 5,
  min_distance_m: 100,
  max_distance_m: 145,
} as Dataset;

describe("explore helpers", () => {
  it("keeps microsecond precision in timestamps", () => {
    expect(timeAt(dataset, 0)).toBe("2026-01-01T00:00:00.000250Z");
    expect(timeAt(dataset, 1.5)).toBe("2026-01-01T00:00:01.500250Z");
    expect(timeAt(dataset, -0.001)).toBe("2025-12-31T23:59:59.999250Z");
  });

  it("maps distances to the channels inside the range", () => {
    const q = toQuery(dataset, { start_s: 0, end_s: 1, min_m: 106, max_m: 125 });
    expect([q.min_channel, q.max_channel]).toEqual([2, 5]);
    const edge = toQuery(dataset, fullSelection(dataset));
    expect([edge.min_channel, edge.max_channel]).toEqual([0, 9]);
    expect(toQuery(dataset, { start_s: 0, end_s: 1, min_m: 101, max_m: 104 }).min_channel).toBe(10);
  });

  it("fits the initial selection under the query limit", () => {
    const s = initialSelection(dataset, 2500);
    expect(estimateSamples(dataset, s)).toBe(2500);
    expect(estimateSamples(dataset, fullSelection(dataset))).toBe(10000);
  });

  it("validates selections", () => {
    expect(selectionError({ start_s: 2, end_s: 1, min_m: 0, max_m: 1 })).toMatch(/Start time/);
    expect(selectionError({ start_s: 0, end_s: 1, min_m: 5, max_m: 1 })).toMatch(/distance/);
    expect(selectionError({ start_s: NaN, end_s: 1, min_m: 0, max_m: 1 })).toMatch(/number/);
  });

  it("formats bytes", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(2048)).toBe("2.00 KB");
  });
});
