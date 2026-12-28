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

export interface AppConfig {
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

export interface ParquetFile {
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

export interface QueryStats {
  elapsed_ms: number;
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
  files: (id: string, signal?: AbortSignal) => request<ParquetFile[]>(`/datasets/${id}/files`, { signal }),
  measurements: (id: string, q: MeasurementQuery, signal?: AbortSignal) => {
    const params = new URLSearchParams({
      start: q.start,
      end: q.end,
      min_channel: String(q.min_channel),
      max_channel: String(q.max_channel),
    });
    return request<Measurements>(`/datasets/${id}/measurements?${params}`, { signal });
  },
};

export const errorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error));
