export interface GeneratorParams {
  name: string;
  duration_s: number;
  sampling_frequency_hz: number;
  n_channels: number;
  channel_spacing_m: number;
  noise_std: number;
  sine_amplitude: number;
  sine_frequency_hz: number;
  event_type: "propagating" | "localized";
  event_count: number;
  event_amplitude: number;
  event_frequency_hz: number;
  propagation_velocity_m_s: number;
  seed: number;
}

export type Strategy = "time" | "spatial" | "time_spatial";

export const STRATEGY_LABELS: Record<Strategy, string> = {
  time: "Time",
  spatial: "Spatial",
  time_spatial: "Time + spatial",
};

export interface AppConfig {
  partition_strategy: Strategy;
  channels_per_partition: number;
  compression_level: number | null;
  compression_levels: Record<string, { minimum: number; maximum: number; default: number }>;
  max_benchmark_samples: number;
  benchmark_patterns: Record<string, string>;

  max_query_samples: number;
  max_generated_samples: number;
  partition_duration_s: number;
  row_group_size: number;
  compression: string;
  compression_codecs: string[];
  generator_defaults: GeneratorParams;
}

export interface Health {
  status: "ok" | "degraded";
  version: string;
  catalog: "ok" | "unavailable";
  detail: string | null;
}

export interface Source {
  id: string;
  name: string;
  kind: string;
  raw_path: string;
  created_at: string;
  dataset_id: string | null;
  metadata: { n_samples: number; n_channels: number; sampling_frequency_hz: number };
}

export interface ImportRequest {
  source_id: string;
  partition_duration_s: number;
  row_group_size: number;
  compression: string;
}

export interface Dataset {
  id: string;
  name: string;
  source_id: string;
  source_kind: string;
  start_time: string;
  end_time: string;
  duration_s: number;
  sampling_frequency_hz: number;
  n_samples: number;
  n_channels: number;
  channel_spacing_m: number;
  min_distance_m: number;
  max_distance_m: number;
  units: string;
  data_type: string;
  schema_version: number;
  storage_layout: string;
  partition_duration_s: number;
  row_group_size: number;
  compression: string;
  processing_history: { operation: string; at: string }[];
  created_at: string;
  file_count: number;
  row_count: number;
  storage_bytes: number;
  raw_value_bytes: number;
  layout_id: string;
  layout_count: number;
  partition_strategy: Strategy;
  total_storage_bytes: number;
}

export interface GroundTruthEvent {
  type: string;
  onset_s: number;
  channel: number;
  distance_m: number;
  amplitude: number;
  frequency_hz: number;
}

export interface DatasetDetail extends Dataset {
  ground_truth: { events?: GroundTruthEvent[] };
  generator: { params?: GeneratorParams };
}

export interface StorageLayout {
  id: string;
  dataset_id: string;
  name: string;
  strategy: Strategy;
  partition_duration_s: number | null;
  channels_per_partition: number | null;
  row_group_size: number;
  compression: string;
  compression_level: number | null;
  location: string;
  file_count: number;
  row_count: number;
  storage_bytes: number;
  compression_ratio: number;
  ingestion_ms: number;
  created_at: string;
  primary: boolean;
}

export interface LayoutRequest {
  name?: string;
  strategy: Strategy;
  partition_duration_s?: number;
  channels_per_partition?: number;
  row_group_size: number;
  compression: string;
  compression_level?: number;
}

export interface ParquetFile {
  layout_id: string;
  partition_index: number;
  path: string;
  start_time: string;
  end_time: string;
  min_channel: number;
  max_channel: number;
  row_count: number;
  file_size: number;
  compression: string;
}

export interface ParquetFileDetail extends ParquetFile {
  num_rows: number;
  num_row_groups: number;
  format_version: string;
  created_by: string;
  footer_bytes: number;
  layout: string;
  row_groups: { index: number; num_rows: number; uncompressed_bytes: number }[];
  columns: {
    name: string;
    physical_type: string;
    compression: string;
    encodings: string[];
    compressed_bytes: number;
    uncompressed_bytes: number;
  }[];
}

export interface BenchmarkRequest {
  dataset_id: string;
  layout_ids: string[];
  patterns: string[];
  repetitions: number;
  seed: number;
  max_samples: number;
  name?: string;
}

export interface BenchmarkLayout {
  key: string;
  name: string;
  strategy: Strategy;
  partition_duration_s: number | null;
  channels_per_partition: number | null;
  row_group_size: number;
  compression: string;
  compression_level: number | null;
  file_count: number;
  row_count: number;
  storage_bytes: number;
  ingestion_ms: number;
  compression_ratio: number;
}

export interface WorkloadItem {
  pattern: string;
  t0: number;
  t1: number;
  c0: number;
  c1: number;
  limited: boolean;
  samples: number;
}

export interface BenchmarkRun {
  id: string;
  dataset_id: string;
  dataset_name: string;
  name: string;
  config: { repetitions: number; seed: number; max_samples: number; reference: string; raw_value_bytes: number; workload: WorkloadItem[] };
  layouts: BenchmarkLayout[];
  correct: boolean;
  duration_ms: number;
  created_at: string;
}

export interface BenchmarkResult {
  layout_key: string;
  layout_exists: boolean;
  pattern: string;
  correct: boolean;
  error: string | null;
  samples: number;
  limited: boolean;
  runs: number;
  min_ms: number | null;
  median_ms: number | null;
  max_ms: number | null;
  mean_ms: number | null;
  metadata_lookup_ms: number | null;
  parquet_retrieval_ms: number | null;
  files_candidates: number;
  files_read: number;
  row_groups_read: number;
  rows_scanned: number;
  accessed_file_bytes: number;
}

export interface BenchmarkDetail extends BenchmarkRun {
  results: BenchmarkResult[];
}

export interface QueryStats {
  elapsed_ms: number;
  metadata_lookup_ms: number;
  parquet_retrieval_ms: number;
  files_candidates: number;
  accessed_file_bytes: number;
  files_total: number;
  files_read: number;
  row_groups_total: number;
  row_groups_read: number;
  rows_scanned: number;
  rows_returned: number;
  bytes_read: number;
  sample_limit: number;
}

export interface Measurements {
  dataset_id: string;
  layout_id: string;
  start_time: string | null;
  end_time: string | null;
  first_sample_index: number;
  times_s: number[];
  channels: number[];
  distances_m: number[];
  values: number[][];
  units: string;
  stats: QueryStats;
}

export interface MeasurementQuery {
  start: string;
  end: string;
  min_channel: number;
  max_channel: number;
}

export class ApiError extends Error {
  constructor(message: string, readonly code: string, readonly status: number) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("Cannot reach the Seismic Data Explorer server.", "network_error", 0);
  }
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const error = body?.error ?? { message: body?.detail ?? `Request failed (${response.status})`, code: "http_error" };
    throw new ApiError(error.message, error.code, response.status);
  }
  if (body === null) throw new ApiError("The server returned an unreadable response.", "bad_response", response.status);
  return body as T;
}

const post = <T>(path: string, body: unknown) =>
  request<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const api = {
  health: () => request<Health>("/health"),
  config: () => request<AppConfig>("/config"),
  sources: () => request<Source[]>("/sources"),
  generate: (params: GeneratorParams) => post<Source>("/sources/generate", params),
  importSource: (body: ImportRequest) => post<Dataset>("/datasets/import", body),
  datasets: () => request<Dataset[]>("/datasets"),
  dataset: (id: string, signal?: AbortSignal) => request<DatasetDetail>(`/datasets/${id}`, { signal }),
  files: (id: string, signal?: AbortSignal, layoutId?: string) =>
    request<ParquetFile[]>(`/datasets/${id}/files${layoutId ? `?layout_id=${layoutId}` : ""}`, { signal }),
  layouts: (id: string, signal?: AbortSignal) => request<StorageLayout[]>(`/datasets/${id}/layouts`, { signal }),
  createLayout: (id: string, body: LayoutRequest) => post<StorageLayout>(`/datasets/${id}/layouts`, body),
  deleteLayout: (layoutId: string) => request<void>(`/layouts/${layoutId}`, { method: "DELETE" }),
  layoutFiles: (layoutId: string, signal?: AbortSignal) => request<ParquetFile[]>(`/layouts/${layoutId}/files`, { signal }),
  inspectFile: (layoutId: string, index: number, signal?: AbortSignal) =>
    request<ParquetFileDetail>(`/layouts/${layoutId}/files/${index}`, { signal }),
  benchmarks: (datasetId?: string) => request<BenchmarkRun[]>(`/benchmarks${datasetId ? `?dataset_id=${datasetId}` : ""}`),
  benchmark: (id: string, signal?: AbortSignal) => request<BenchmarkDetail>(`/benchmarks/${id}`, { signal }),
  runBenchmark: (body: BenchmarkRequest) => post<BenchmarkDetail>("/benchmarks", body),
  measurements: (id: string, q: MeasurementQuery, signal?: AbortSignal, layoutId?: string) => {
    const params = new URLSearchParams({
      start: q.start,
      end: q.end,
      min_channel: String(q.min_channel),
      max_channel: String(q.max_channel),
    });
    if (layoutId) params.set("layout_id", layoutId);
    return request<Measurements>(`/datasets/${id}/measurements?${params}`, { signal });
  },
};

export const errorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error));
