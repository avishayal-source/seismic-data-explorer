import { describe, expect, it } from "vitest";
import type { Dataset } from "./api";
import type { ParquetFile } from "./api";
import { parseRoute, routeHash } from "./routes";
import { estimateFiles, partitionGrid, partitionMap } from "./storage";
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

describe("routes and storage", () => {
  it("parses view routes and legacy dataset hashes", () => {
    expect(parseRoute("#abc")).toEqual({ view: "explorer", dataset: "abc" });
    expect(parseRoute("#/storage/abc")).toEqual({ view: "storage", dataset: "abc" });
    expect(parseRoute("")).toEqual({ view: "explorer", dataset: null });
    expect(routeHash("performance", "x")).toBe("#/performance/x");
  });

  it("estimates partition counts and tiles a partition map", () => {
    expect(estimateFiles(dataset, "time_spatial", 1, 4)).toBe(30);
    expect(estimateFiles(dataset, "spatial", 1, 4)).toBe(3);
    const file = (i: number, s: number, e: number, c0: number, c1: number) =>
      ({ partition_index: i, start_time: timeAt(dataset, s), end_time: timeAt(dataset, e), min_channel: c0, max_channel: c1, file_size: 1024 }) as ParquetFile;
    const files = [file(0, 0, 0.99, 0, 4), file(1, 0, 0.99, 5, 9), file(2, 1, 1.99, 0, 4), file(3, 1, 1.99, 5, 9)];
    const grid = partitionGrid(partitionMap(dataset, files), files);
    expect(grid.x).toEqual([0, 1, 2]);
    expect(grid.y).toEqual([100, 125, 150]);
    expect(grid.customdata).toEqual([[0, 2], [1, 3]]);
  });
});
