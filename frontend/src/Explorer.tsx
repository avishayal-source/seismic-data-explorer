import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { api, errorMessage, type DatasetDetail, type Measurements, type ParquetFile, type StorageLayout } from "./api";
import {
  colorLimit, estimateSamples, fmt, formatBytes, fullSelection, heatmapGrid, initialSelection,
  offsetOf, selectionError, toQuery, waveform, type Selection,
} from "./explore";
import { Plot } from "./Plot";
import { describeLayout, ErrorBox, Field, isAbort, Loading, Stat } from "./ui";

type Draft = Record<keyof Selection, string>;
const KEYS: [keyof Selection, string][] = [
  ["start_s", "Start time (s)"],
  ["end_s", "End time (s)"],
  ["min_m", "Start distance (m)"],
  ["max_m", "End distance (m)"],
];

const toDraft = (s: Selection) => Object.fromEntries(KEYS.map(([k]) => [k, String(s[k])])) as Draft;
const fromDraft = (d: Draft) =>
  Object.fromEntries(KEYS.map(([k]) => [k, d[k].trim() === "" ? NaN : Number(d[k])])) as unknown as Selection;

export function Explorer({ id, limit }: { id: string; limit: number }) {
  const [meta, setMeta] = useState<{ dataset: DatasetDetail; files: ParquetFile[]; layouts: StorageLayout[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    Promise.all([api.dataset(id, controller.signal), api.files(id, controller.signal), api.layouts(id, controller.signal)])
      .then(([dataset, files, layouts]) => setMeta({ dataset, files, layouts }))
      .catch((e) => !isAbort(e) && setError(errorMessage(e)));
    return () => controller.abort();
  }, [id, attempt]);

  if (error) return <ErrorBox message={error} onRetry={() => setAttempt(attempt + 1)} />;
  if (!meta) return <Loading label="Loading dataset metadata…" />;
  return (
    <div className="stack">
      <Overview dataset={meta.dataset} files={meta.files} />
      <QueryView dataset={meta.dataset} limit={limit} layouts={meta.layouts} />
    </div>
  );
}

function Overview({ dataset: d, files }: { dataset: DatasetDetail; files: ParquetFile[] }) {
  const events = d.ground_truth.events ?? [];
  return (
    <section className="card" aria-label="Dataset metadata">
      <div className="card-head">
        <h2 className="title">{d.name}</h2>
        <span className="muted mono">{d.id.slice(0, 8)}</span>
      </div>
      <dl className="stats">
        <Stat label="Duration" value={`${fmt(d.duration_s)} s`} />
        <Stat label="Sampling rate" value={`${fmt(d.sampling_frequency_hz)} Hz`} />
        <Stat label="Channels" value={fmt(d.n_channels)} />
        <Stat label="Spacing" value={`${fmt(d.channel_spacing_m)} m`} />
        <Stat label="Coverage" value={`${fmt(d.min_distance_m)}–${fmt(d.max_distance_m)} m`} />
        <Stat label="Parquet files" value={fmt(d.file_count)} testId="file-count" />
        <Stat label="Measurements" value={fmt(d.row_count)} />
        <Stat label="Stored size" value={formatBytes(d.storage_bytes)} />
      </dl>
      <details>
        <summary>Metadata and storage details</summary>
        <dl className="details">
          <div><dt>Start (UTC)</dt><dd className="mono">{d.start_time}</dd></div>
          <div><dt>End (UTC)</dt><dd className="mono">{d.end_time}</dd></div>
          <div><dt>Source</dt><dd>{d.source_kind} <span className="mono">{d.source_id.slice(0, 8)}</span></dd></div>
          <div><dt>Units / type</dt><dd>{d.units} · {d.data_type}</dd></div>
          <div><dt>Layout</dt><dd>{d.storage_layout} (schema v{d.schema_version})</dd></div>
          <div><dt>Layouts</dt><dd>{d.layout_count} · {formatBytes(d.total_storage_bytes)} total</dd></div>
          <div><dt>Row group size</dt><dd>{fmt(d.row_group_size)} rows</dd></div>
          <div><dt>Compression</dt><dd>{d.compression} · raw values {formatBytes(d.raw_value_bytes)}</dd></div>
          {d.generator.params && <div><dt>Seed</dt><dd>{d.generator.params.seed}</dd></div>}
          <div><dt>History</dt><dd>{d.processing_history.map((h) => h.operation).join(", ")}</dd></div>
        </dl>
        {events.length > 0 && (
          <>
            <h3>Ground-truth events</h3>
            <ul className="events">
              {events.map((e, i) => (
                <li key={i}>
                  {e.type} at {fmt(e.onset_s)} s, channel {e.channel} ({fmt(e.distance_m)} m), {fmt(e.frequency_hz)} Hz
                </li>
              ))}
            </ul>
          </>
        )}
        <h3>Parquet files of the primary layout</h3>
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>File</th><th>Time (s)</th><th>Channels</th><th>Rows</th><th>Size</th><th>Codec</th></tr>
            </thead>
            <tbody>
              {files.map((f) => (
                <tr key={f.partition_index}>
                  <td className="mono" title={f.path}>{f.path.split("/").pop()}</td>
                  <td>{fmt(offsetOf(d, f.start_time), 4)}–{fmt(offsetOf(d, f.end_time), 4)}</td>
                  <td>{f.min_channel}–{f.max_channel}</td>
                  <td>{fmt(f.row_count)}</td>
                  <td>{formatBytes(f.file_size)}</td>
                  <td>{f.compression}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}

function QueryView({ dataset, limit, layouts }: { dataset: DatasetDetail; limit: number; layouts: StorageLayout[] }) {
  const [layoutId, setLayoutId] = useState(dataset.layout_id);
  const applied = useRef<Selection | null>(null);
  const initial = useMemo(() => initialSelection(dataset, limit), [dataset, limit]);
  const [draft, setDraft] = useState<Draft>(() => toDraft(initial));
  const [result, setResult] = useState<Measurements | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);

  const query = useCallback(
    async (selection: Selection, layout: string) => {
      applied.current = selection;
      const problem = selectionError(selection);
      controller.current?.abort();
      if (problem) {
        setResult(null);
        setLoading(false);
        setError(problem);
        return;
      }
      const current = new AbortController();
      controller.current = current;
      setLoading(true);
      setError(null);
      try {
        setResult(await api.measurements(dataset.id, toQuery(dataset, selection), current.signal, layout));
      } catch (e) {
        if (isAbort(e)) return;
        setResult(null);
        setError(errorMessage(e));
      } finally {
        if (controller.current === current) setLoading(false);
      }
    },
    [dataset],
  );

  useEffect(() => {
    query(initial, dataset.layout_id);
    return () => controller.current?.abort();
  }, [query, initial, dataset.layout_id]);

  const apply = (selection: Selection) => {
    setDraft(toDraft(selection));
    query(selection, layoutId);
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    query(fromDraft(draft), layoutId);
  };
  const estimate = estimateSamples(dataset, fromDraft(draft));
  const truncated = dataset.n_samples * dataset.n_channels > limit;

  return (
    <>
      <section className="card">
        <div className="card-head">
          <h2>Range selection</h2>
          <Field label="Storage layout">
            {(fid) => (
              <select id={fid} value={layoutId} onChange={(e) => {
                setLayoutId(e.target.value);
                query(applied.current ?? initial, e.target.value);
              }}>
                {layouts.map((l) => (
                  <option key={l.id} value={l.id}>{l.name} · {describeLayout(l)}</option>
                ))}
              </select>
            )}
          </Field>
        </div>
        <form className="range" onSubmit={submit} noValidate aria-label="Range selection">
          {KEYS.map(([key, label]) => (
            <Field key={key} label={label}>
              {(fid) => (
                <input
                  id={fid}
                  type="number"
                  step="any"
                  value={draft[key]}
                  onChange={(e) => setDraft({ ...draft, [key]: e.target.value })}
                />
              )}
            </Field>
          ))}
          <div className="actions">
            <button type="submit" disabled={loading}>Apply range</button>
            <button type="button" className="secondary" disabled={loading} onClick={() => apply(fullSelection(dataset))}>
              Full dataset
            </button>
          </div>
        </form>
        <p className={estimate > limit ? "warn" : "muted"}>
          About {fmt(estimate)} samples selected · query limit {fmt(limit)}
          {truncated && " · the first view was trimmed to fit the limit"}
        </p>
      </section>

      {loading && <Loading label="Querying measurements…" />}
      {error && <ErrorBox message={error} />}
      {result && (
        <div className={`stack ${loading ? "stale" : ""}`}>
          {result.values.length === 0 ? (
            <section className="card empty" role="status">
              <h3>No measurements in this range</h3>
              <p className="muted">
                This dataset covers 0–{fmt(fullSelection(dataset).end_s, 4)} s and {fmt(dataset.min_distance_m)}–
                {fmt(dataset.max_distance_m)} m every {fmt(dataset.channel_spacing_m)} m.
              </p>
            </section>
          ) : (
            <Charts result={result} onZoom={apply} />
          )}
          <section className="card" aria-label="Query statistics">
            <h2>Query statistics</h2>
            <dl className="stats">
              <Stat label="Execution time" value={`${fmt(result.stats.elapsed_ms, 1)} ms`} testId="stat-elapsed" />
              <Stat label="Metadata lookup" value={`${fmt(result.stats.metadata_lookup_ms, 1)} ms`} />
              <Stat label="Parquet retrieval" value={`${fmt(result.stats.parquet_retrieval_ms, 1)} ms`} />
              <Stat label="Candidate files" value={fmt(result.stats.files_candidates)} />
              <Stat label="Files accessed" value={`${result.stats.files_read} / ${result.stats.files_total}`} testId="stat-files" />
              <Stat label="Accessed file size" value={formatBytes(result.stats.accessed_file_bytes)} />
              <Stat label="Row groups read" value={`${result.stats.row_groups_read} / ${result.stats.row_groups_total}`} />
              <Stat label="Rows scanned" value={fmt(result.stats.rows_scanned)} testId="stat-scanned" />
              <Stat label="Rows returned" value={fmt(result.stats.rows_returned)} testId="stat-returned" />
              <Stat label="Decoded column chunks" value={formatBytes(result.stats.bytes_read)} />
            </dl>
            <p className="muted note">
              Accessed file size is the total size of the opened files. Decoded column chunks is the compressed size of
              the columns used, from Parquet metadata. Neither measures physical disk reads.
            </p>
          </section>
        </div>
      )}
    </>
  );
}

const AXIS = { gridcolor: "#e3e7ec", zeroline: false };

function Charts({ result, onZoom }: { result: Measurements; onZoom: (s: Selection) => void }) {
  const [channel, setChannel] = useState(result.channels[Math.floor(result.channels.length / 2)]);
  const [zoom, setZoom] = useState<Partial<Selection>>({});

  useEffect(() => {
    setZoom({});
  }, [result]);

  const active = result.channels.includes(channel) ? channel : result.channels[Math.floor(result.channels.length / 2)];
  const distance = result.distances_m[result.channels.indexOf(active)];
  const grid = useMemo(() => heatmapGrid(result), [result]);
  const range = useMemo(() => colorLimit(result), [result]);

  const heatData = useMemo(
    () => [
      {
        type: "heatmap",
        x: result.times_s,
        y: result.distances_m,
        z: grid,
        zmin: -range,
        zmax: range,
        colorscale: "RdBu",
        reversescale: true,
        colorbar: { title: { text: result.units }, thickness: 12 },
        hovertemplate: "t=%{x:.3f} s<br>d=%{y} m<br>%{z:.3f}<extra></extra>",
      },
    ],
    [result, grid, range],
  );
  const heatLayout = useMemo(
    () => ({
      margin: { l: 60, r: 10, t: 10, b: 45 },
      uirevision: `${result.start_time}-${result.end_time}-${result.channels.length}-${result.channels[0]}`,
      xaxis: { ...AXIS, title: { text: "Time (s)" } },
      yaxis: { ...AXIS, title: { text: "Distance (m)" } },
      shapes: [{ type: "line", xref: "paper", x0: 0, x1: 1, y0: distance, y1: distance, line: { color: "#111827", width: 1.5, dash: "dot" } }],
    }),
    [result, distance],
  );

  const waveData = useMemo(
    () => [{ type: "scatter", mode: "lines", x: result.times_s, y: waveform(result, active), line: { color: "#0f6e8c", width: 1.5 } }],
    [result, active],
  );
  const waveLayout = useMemo(
    () => ({
      margin: { l: 60, r: 20, t: 10, b: 45 },
      xaxis: { ...AXIS, title: { text: "Time (s)" } },
      yaxis: { ...AXIS, title: { text: result.units } },
      showlegend: false,
    }),
    [result],
  );

  const view: Selection = {
    start_s: result.times_s[0],
    end_s: result.times_s[result.times_s.length - 1],
    min_m: result.distances_m[0],
    max_m: result.distances_m[result.distances_m.length - 1],
    ...zoom,
  };

  const round = (n: number) => Math.round(n * 1e6) / 1e6;

  return (
    <>
      <section className="card" aria-label="Heatmap">
        <div className="card-head">
          <div>
            <h2>Time–distance heatmap</h2>
            <p className="muted">Click to inspect a channel. Drag to zoom.</p>
          </div>
          <button
            type="button"
            className="secondary"
            disabled={Object.keys(zoom).length === 0}
            onClick={() => onZoom(view)}
          >
            Use visible range
          </button>
        </div>
        <Plot
          className="plot heatmap"
          label="Time-distance heatmap"
          data={heatData}
          layout={heatLayout}
          events={{
            plotly_click: (e) => {
              const index = result.distances_m.indexOf(Number(e.points?.[0]?.y));
              if (index >= 0) setChannel(result.channels[index]);
            },
            plotly_relayout: (e) => {
              if (e["xaxis.autorange"] || e["yaxis.autorange"]) return setZoom({});
              const next: Partial<Selection> = {};
              const x = e["xaxis.range[0]"] !== undefined ? [e["xaxis.range[0]"], e["xaxis.range[1]"]] : e["xaxis.range"];
              const y = e["yaxis.range[0]"] !== undefined ? [e["yaxis.range[0]"], e["yaxis.range[1]"]] : e["yaxis.range"];
              if (x) [next.start_s, next.end_s] = [round(Math.min(...x)), round(Math.max(...x))];
              if (y) [next.min_m, next.max_m] = [round(Math.min(...y)), round(Math.max(...y))];
              if (Object.keys(next).length) setZoom((z) => ({ ...z, ...next }));
            },
          }}
        />
      </section>
      <section className="card" aria-label="Waveform">
        <div className="card-head">
          <h2>
            Waveform · channel <span data-testid="active-channel">{active}</span> ({fmt(distance)} m)
          </h2>
          <Field label="Channel">
            {(fid) => (
              <select id={fid} value={active} onChange={(e) => setChannel(Number(e.target.value))}>
                {result.channels.map((c, i) => (
                  <option key={c} value={c}>
                    {c} ({fmt(result.distances_m[i])} m)
                  </option>
                ))}
              </select>
            )}
          </Field>
        </div>
        <Plot className="plot waveform" label="Channel waveform" data={waveData} layout={waveLayout} />
      </section>
    </>
  );
}
