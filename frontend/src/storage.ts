import type { Dataset, ParquetFile } from "./api";
import { offsetOf } from "./explore";

export interface Block {
  index: number;
  t0: number;
  t1: number;
  d0: number;
  d1: number;
}

/** Expand each file's bounds to the full cells it covers so partitions tile without gaps. */
export function partitionMap(dataset: Dataset, files: ParquetFile[]): Block[] {
  const dt = 1 / dataset.sampling_frequency_hz;
  const spacing = dataset.channel_spacing_m;
  const time = (i: number) => (i * 1e6) / dataset.sampling_frequency_hz / 1e6;
  return files.map((f) => ({
    index: f.partition_index,
    t0: time(Math.round(offsetOf(dataset, f.start_time) / dt)),
    t1: time(Math.round(offsetOf(dataset, f.end_time) / dt) + 1),
    d0: dataset.min_distance_m + f.min_channel * spacing,
    d1: dataset.min_distance_m + (f.max_channel + 1) * spacing,
  }));
}

export function outline(blocks: Block[]) {
  const x: (number | null)[] = [];
  const y: (number | null)[] = [];
  const custom: (number | null)[] = [];
  for (const b of blocks) {
    x.push(b.t0, b.t1, b.t1, b.t0, b.t0, null);
    y.push(b.d0, b.d0, b.d1, b.d1, b.d0, null);
    custom.push(b.index, b.index, b.index, b.index, b.index, null);
  }
  return { x, y, customdata: custom };
}

export function estimateFiles(dataset: Dataset, strategy: string, duration: number, channels: number): number {
  const steps = strategy === "spatial" ? dataset.n_samples : Math.max(1, Math.round(duration * dataset.sampling_frequency_hz));
  const width = strategy === "time" ? dataset.n_channels : channels;
  if (!(steps > 0) || !(width > 0)) return 0;
  return Math.ceil(dataset.n_samples / steps) * Math.ceil(dataset.n_channels / width);
}

/** A heatmap grid of partitions colored by file size, using cell edges. */
export function partitionGrid(blocks: Block[], files: ParquetFile[]) {
  const ts = [...new Set(blocks.flatMap((b) => [b.t0, b.t1]))].sort((a, b) => a - b);
  const ds = [...new Set(blocks.flatMap((b) => [b.d0, b.d1]))].sort((a, b) => a - b);
  const ti = new Map(ts.map((v, i) => [v, i]));
  const di = new Map(ds.map((v, i) => [v, i]));
  const z = ds.slice(1).map(() => ts.slice(1).map(() => null as number | null));
  const ids = ds.slice(1).map(() => ts.slice(1).map(() => null as number | null));
  blocks.forEach((b, i) => {
    const r = di.get(b.d0)!, c = ti.get(b.t0)!;
    z[r][c] = files[i].file_size / 1024;
    ids[r][c] = b.index;
  });
  return { x: ts, y: ds, z, customdata: ids };
}
