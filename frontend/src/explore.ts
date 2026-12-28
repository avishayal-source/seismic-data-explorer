import type { Dataset, MeasurementQuery, Measurements } from "./api";

/** A time range in seconds from the dataset start and a distance range in meters. */
export interface Selection {
  start_s: number;
  end_s: number;
  min_m: number;
  max_m: number;
}

export function epochMicros(iso: string): number {
  const fraction = /\.(\d+)/.exec(iso)?.[1] ?? "";
  const whole = Date.parse(iso.replace(/\.\d+/, ""));
  return whole * 1000 + Number(fraction.padEnd(6, "0").slice(0, 6));
}

export function isoFromMicros(micros: number): string {
  const ms = Math.floor(micros / 1000);
  const rest = micros - ms * 1000;
  const iso = new Date(ms).toISOString();
  return `${iso.slice(0, -1)}${String(rest).padStart(3, "0")}Z`;
}

export function timeAt(dataset: Dataset, offset_s: number): string {
  return isoFromMicros(epochMicros(dataset.start_time) + Math.round(offset_s * 1e6));
}

export function offsetOf(dataset: Dataset, iso: string): number {
  return (epochMicros(iso) - epochMicros(dataset.start_time)) / 1e6;
}

export const lastSampleTime = (dataset: Dataset) => offsetOf(dataset, dataset.end_time);

export function fullSelection(dataset: Dataset): Selection {
  return { start_s: 0, end_s: lastSampleTime(dataset), min_m: dataset.min_distance_m, max_m: dataset.max_distance_m };
}

/** The largest window from the dataset start that fits within the query limit. */
export function initialSelection(dataset: Dataset, limit: number): Selection {
  const full = fullSelection(dataset);
  if (dataset.n_samples * dataset.n_channels <= limit) return full;
  const channels = Math.min(dataset.n_channels, limit);
  const samples = Math.max(1, Math.min(dataset.n_samples, Math.floor(limit / channels)));
  return {
    ...full,
    end_s: Math.round(((samples - 1) * 1e6) / dataset.sampling_frequency_hz) / 1e6,
    max_m: dataset.min_distance_m + (channels - 1) * dataset.channel_spacing_m,
  };
}

export function selectionError(s: Selection): string | null {
  if (![s.start_s, s.end_s, s.min_m, s.max_m].every(Number.isFinite)) return "Enter a number for every range bound.";
  if (s.start_s > s.end_s) return "Start time must not be after end time.";
  if (s.min_m > s.max_m) return "Start distance must not be greater than end distance.";
  if (Math.abs(s.start_s) > 1e10 || Math.abs(s.end_s) > 1e10) return "Time bounds are too far from the dataset.";
  return null;
}

/** Convert a distance/time selection to the channel indices that fall inside it. */
export function toQuery(dataset: Dataset, s: Selection): MeasurementQuery {
  const eps = 1e-7;
  let first = Math.ceil((s.min_m - dataset.min_distance_m) / dataset.channel_spacing_m - eps);
  let last = Math.floor((s.max_m - dataset.min_distance_m) / dataset.channel_spacing_m + eps);
  first = Math.max(0, first);
  if (last < first || first >= dataset.n_channels) {
    // Ask for a channel past the end so the backend reports an empty result.
    first = last = dataset.n_channels;
  }
  return {
    start: timeAt(dataset, s.start_s),
    end: timeAt(dataset, s.end_s),
    min_channel: first,
    max_channel: Math.min(last, 2 ** 31 - 1),
  };
}

export function estimateSamples(dataset: Dataset, s: Selection): number {
  if (selectionError(s)) return 0;
  const q = toQuery(dataset, s);
  const channels = Math.min(q.max_channel, dataset.n_channels - 1) - q.min_channel + 1;
  const f = dataset.sampling_frequency_hz;
  const t0 = Math.max(0, Math.ceil(s.start_s * f - 1e-6));
  const t1 = Math.min(dataset.n_samples - 1, Math.floor(s.end_s * f + 1e-6));
  return Math.max(0, channels) * Math.max(0, t1 - t0 + 1);
}

export function heatmapGrid(m: Measurements): number[][] {
  return m.channels.map((_, c) => m.values.map((row) => row[c]));
}

export function colorLimit(m: Measurements): number {
  let peak = 0;
  let sum = 0;
  let count = 0;
  for (const row of m.values) {
    for (const v of row) {
      const a = Math.abs(v);
      if (a > peak) peak = a;
      sum += v * v;
      count++;
    }
  }
  if (!count || peak === 0) return 1;
  return Math.min(peak, 3 * Math.sqrt(sum / count));
}

export function waveform(m: Measurements, channel: number): number[] {
  const c = m.channels.indexOf(channel);
  return c < 0 ? [] : m.values.map((row) => row[c]);
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i++;
  }
  return `${value.toFixed(value < 10 ? 2 : 1)} ${units[i]}`;
}

export const fmt = (n: number, digits = 3) =>
  n.toLocaleString("en-US", { maximumFractionDigits: digits });
