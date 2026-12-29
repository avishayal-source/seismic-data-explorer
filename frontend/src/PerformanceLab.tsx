import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  api, errorMessage, type AppConfig, type BenchmarkDetail, type BenchmarkResult, type BenchmarkRun, type Dataset,
  type StorageLayout,
} from "./api";
import { fmt, formatBytes } from "./explore";
import { Plot } from "./Plot";
import { routeHash } from "./routes";
import { DatasetPicker, describeLayout, ErrorBox, Field, isAbort, Loading } from "./ui";

type Metric = "median_ms" | "mean_ms" | "min_ms" | "max_ms";
const COLORS = ["#0f6e8c", "#e07b39", "#6a4c93", "#3f9c5a", "#c44569", "#b08900", "#4a5d73", "#2bb3a3"];

export function PerformanceLab({ config, datasets, dataset, onSelect }: {
  config: AppConfig; datasets: Dataset[]; dataset: Dataset; onSelect: (id: string) => void;
}) {
  const [history, setHistory] = useState<BenchmarkRun[] | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [run, setRun] = useState<BenchmarkDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const list = await api.benchmarks();
      setHistory(list);
      setRunId((id) => id ?? list.find((r) => r.dataset_id === dataset.id)?.id ?? null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [dataset.id]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  useEffect(() => {
    if (!runId || run?.id === runId) return;
    const c = new AbortController();
    setError(null);
    api.benchmark(runId, c.signal).then(setRun).catch((e) => !isAbort(e) && setError(errorMessage(e)));
    return () => c.abort();
  }, [runId, run?.id]);

  return (
    <div className="stack">
      <section className="card card-head page-head">
        <div>
          <h2 className="title">Performance Lab</h2>
          <p className="muted">Run the same query workload against several storage layouts and compare the measurements.</p>
        </div>
        <DatasetPicker datasets={datasets} value={dataset.id} onChange={(id) => {
          onSelect(id);
          setRunId(history?.find((r) => r.dataset_id === id)?.id ?? null);
          setRun(null);
        }} />
      </section>
      {error && <ErrorBox message={error} />}
      <div className="split">
        <div className="stack">
          <BenchmarkForm key={dataset.id} config={config} dataset={dataset} onDone={(r) => {
            setRun(r);
            setRunId(r.id);
            refresh();
          }} />
          <section className="card">
            <h2>Previous benchmarks</h2>
            {!history ? <Loading label="Loading history…" /> : history.length === 0 ? (
              <p className="muted">No benchmarks have been run yet.</p>
            ) : (
              <ul className="dataset-list" aria-label="Benchmark history">
                {history.map((r) => (
                  <li key={r.id}>
                    <button type="button" aria-current={r.id === runId} onClick={() => setRunId(r.id)}>
                      <strong>{r.name}</strong>
                      <small>{r.dataset_name} · {r.layouts.length} layouts · {r.config.repetitions} reps</small>
                      <small>{new Date(r.created_at).toLocaleString()} · {r.correct ? "correct" : "failed checks"}</small>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
        <div className="stack">
          {runId && run?.id !== runId && !error && <Loading label="Loading benchmark…" />}
          {run && run.id === runId && <Results run={run} config={config} />}
          {!runId && (
            <section className="card empty">
              <h3>No results for this dataset</h3>
              <p className="muted">Select layouts and query patterns, then run a benchmark.</p>
            </section>
          )}
        </div>
      </div>
    </div>
  );
}

function toggle(list: string[], value: string) {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

function BenchmarkForm({ config, dataset, onDone }: { config: AppConfig; dataset: Dataset; onDone: (r: BenchmarkDetail) => void }) {
  const patterns = Object.entries(config.benchmark_patterns);
  const [layouts, setLayouts] = useState<StorageLayout[] | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [picked, setPicked] = useState(patterns.map(([k]) => k));
  const [reps, setReps] = useState("5");
  const [seed, setSeed] = useState("0");
  const [limit, setLimit] = useState(String(config.max_benchmark_samples));
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const c = new AbortController();
    api.layouts(dataset.id, c.signal).then((l) => {
      setLayouts(l);
      setChosen(l.slice(0, 8).map((x) => x.id));
    }).catch((e) => !isAbort(e) && setError(errorMessage(e)));
    return () => c.abort();
  }, [dataset.id]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!chosen.length || !picked.length) return setError("Select at least one layout and one query pattern.");
    setBusy(true);
    setError(null);
    try {
      const run = await api.runBenchmark({
        dataset_id: dataset.id,
        layout_ids: layouts!.filter((l) => chosen.includes(l.id)).map((l) => l.id),
        patterns: patterns.map(([k]) => k).filter((k) => picked.includes(k)),
        repetitions: Number(reps),
        seed: Number(seed),
        max_samples: Number(limit),
        ...(name.trim() ? { name: name.trim() } : {}),
      });
      onDone(run);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <h2>Benchmark scenario</h2>
      <form className="stack" onSubmit={submit} noValidate aria-label="Benchmark scenario">
        <fieldset>
          <legend>Storage layouts</legend>
          {!layouts && !error && <Loading label="Loading layouts…" />}
          {layouts?.map((l) => (
            <label key={l.id} className="check">
              <input type="checkbox" checked={chosen.includes(l.id)} onChange={() => setChosen(toggle(chosen, l.id))} />
              <span>{l.name}<small>{describeLayout(l)}</small></span>
            </label>
          ))}
          {layouts?.length === 1 && (
            <p className="muted">This dataset has one layout. <a href={routeHash("storage", dataset.id)}>Create more in Storage Manager.</a></p>
          )}
        </fieldset>
        <fieldset>
          <legend>Query patterns</legend>
          {patterns.map(([k, label]) => (
            <label key={k} className="check">
              <input type="checkbox" checked={picked.includes(k)} onChange={() => setPicked(toggle(picked, k))} />
              <span>{label}</span>
            </label>
          ))}
        </fieldset>
        <div className="grid-fields">
          <Field label="Repetitions">{(id) => <input id={id} type="number" min={1} max={50} value={reps} onChange={(e) => setReps(e.target.value)} />}</Field>
          <Field label="Workload seed">{(id) => <input id={id} type="number" min={0} value={seed} onChange={(e) => setSeed(e.target.value)} />}</Field>
          <Field label="Max samples per query">{(id) => <input id={id} type="number" value={limit} onChange={(e) => setLimit(e.target.value)} />}</Field>
          <Field label="Benchmark name">{(id) => <input id={id} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />}</Field>
        </div>
        {error && <ErrorBox message={error} />}
        {busy && <Loading label="Running benchmark…" />}
        <button type="submit" disabled={busy || !layouts}>{busy ? "Running…" : "Run benchmark"}</button>
      </form>
    </section>
  );
}

const ms = (v: number | null) => (v === null ? "—" : fmt(v, 2));

function Results({ run, config }: { run: BenchmarkDetail; config: AppConfig }) {
  const [metric, setMetric] = useState<Metric>("median_ms");
  const label = (p: string) => config.benchmark_patterns[p] ?? p;
  const patterns = run.config.workload.map((w) => w.pattern);
  const color = (key: string) => COLORS[run.layouts.findIndex((l) => l.key === key) % COLORS.length];
  const get = (key: string, p: string) => run.results.find((r) => r.layout_key === key && r.pattern === p);

  const latency = useMemo(() => ({
    data: run.layouts.map((l, i) => ({
      type: "bar",
      name: l.name,
      x: patterns.map(label),
      y: patterns.map((p) => get(l.key, p)?.[metric] ?? null),
      marker: { color: COLORS[i % COLORS.length] },
    })),
    layout: {
      barmode: "group", margin: { l: 55, r: 10, t: 10, b: 80 }, legend: { orientation: "h", y: 1.12 },
      yaxis: { title: { text: "Latency (ms)" }, gridcolor: "#e3e7ec" }, xaxis: { automargin: true },
    },
  }), [run, metric, config]);

  const storage = useMemo(() => ({
    data: [{
      type: "bar",
      x: run.layouts.map((l) => l.name),
      y: run.layouts.map((l) => l.storage_bytes / 1024),
      text: run.layouts.map((l) => `${fmt(l.compression_ratio, 2)}×`),
      textposition: "auto",
      marker: { color: run.layouts.map((_, i) => COLORS[i % COLORS.length]) },
    }],
    layout: {
      margin: { l: 55, r: 10, t: 10, b: 60 },
      yaxis: { title: { text: "Stored size (KB)" }, gridcolor: "#e3e7ec" },
      xaxis: { type: "category", automargin: true },
      shapes: [{ type: "line", xref: "paper", x0: 0, x1: 1, y0: run.config.raw_value_bytes / 1024,
        y1: run.config.raw_value_bytes / 1024, line: { dash: "dash", color: "#14212e", width: 1 } }],
      annotations: [{ xref: "paper", x: 1, xanchor: "right", y: run.config.raw_value_bytes / 1024, yanchor: "bottom",
        text: "Raw payload", showarrow: false }],
    },
  }), [run]);

  const failures = run.results.filter((r) => !r.correct);
  const nameOf = (r: BenchmarkResult) => run.layouts.find((l) => l.key === r.layout_key)?.name ?? r.layout_key;

  return (
    <>
      <section className="card" aria-label="Benchmark results">
        <div className="card-head">
          <div>
            <h2 className="title">{run.name}</h2>
            <p className="muted">
              {run.dataset_name} · {run.config.repetitions} repetitions · seed {run.config.seed} · ran in {fmt(run.duration_ms / 1000, 2)} s
            </p>
          </div>
          <span className={`badge ${run.correct ? "ok" : "fail"}`} data-testid="correctness">
            {run.correct ? `All ${run.results.length} results correct` : `${failures.length} of ${run.results.length} results incorrect`}
          </span>
        </div>
        <p className="muted">
          Results checked against {run.config.reference === "raw_source" ? "the original raw measurements" : "the first layout"}.
        </p>
        {failures.length > 0 && (
          <ul className="error list">
            {failures.map((r) => <li key={r.layout_key + r.pattern}>{nameOf(r)} · {label(r.pattern)}: {r.error}</li>)}
          </ul>
        )}
      </section>

      <section className="card">
        <h2>Storage efficiency</h2>
        <Plot className="plot small" label="Storage size chart" data={storage.data} layout={storage.layout} />
        <div className="table-wrap">
          <table aria-label="Storage comparison">
            <thead>
              <tr><th>Layout</th><th>Configuration</th><th>Files</th><th>Size</th><th>Ratio</th><th>Ingestion</th></tr>
            </thead>
            <tbody>
              {run.layouts.map((l) => {
                const gone = run.results.some((r) => r.layout_key === l.key && !r.layout_exists);
                return (
                  <tr key={l.key}>
                    <td><span className="swatch" style={{ background: color(l.key) }} />{l.name}{gone && <span className="tag">Deleted</span>}</td>
                    <td>{describeLayout(l)}</td>
                    <td>{fmt(l.file_count)}</td>
                    <td>{formatBytes(l.storage_bytes)}</td>
                    <td>{fmt(l.compression_ratio, 2)}×</td>
                    <td>{fmt(l.ingestion_ms, 1)} ms</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>Query latency</h2>
          <Field label="Chart metric">
            {(id) => (
              <select id={id} value={metric} onChange={(e) => setMetric(e.target.value as Metric)}>
                <option value="median_ms">Median</option>
                <option value="mean_ms">Mean</option>
                <option value="min_ms">Minimum</option>
                <option value="max_ms">Maximum</option>
              </select>
            )}
          </Field>
        </div>
        <Plot className="plot medium" label="Query latency chart" data={latency.data} layout={latency.layout} />
        <div className="table-wrap tall">
          <table aria-label="Latency comparison" className="wide">
            <thead>
              <tr>
                <th>Pattern</th><th>Layout</th><th>Samples</th><th>Min</th><th>Median</th><th>Mean</th><th>Max</th>
                <th>Lookup</th><th>Retrieval</th><th>Files</th><th>Accessed size</th><th>Check</th>
              </tr>
            </thead>
            <tbody>
              {run.results.map((r) => (
                <tr key={r.layout_key + r.pattern}>
                  <td>{label(r.pattern)}</td>
                  <td><span className="swatch" style={{ background: color(r.layout_key) }} />{nameOf(r)}</td>
                  <td>{fmt(r.samples)}{r.limited && <span className="tag">Limited</span>}</td>
                  <td>{ms(r.min_ms)}</td><td>{ms(r.median_ms)}</td><td>{ms(r.mean_ms)}</td><td>{ms(r.max_ms)}</td>
                  <td>{ms(r.metadata_lookup_ms)}</td><td>{ms(r.parquet_retrieval_ms)}</td>
                  <td>{r.files_read}</td>
                  <td>{formatBytes(r.accessed_file_bytes)}</td>
                  <td className={r.correct ? "ok-text" : "fail-text"} title={r.error ?? undefined}>{r.correct ? "Pass" : "Fail"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="muted note">
          Times are in milliseconds. Lookup and retrieval are medians. Accessed size is the total size of opened files.
        </p>
      </section>
    </>
  );
}
