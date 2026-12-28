import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  api, errorMessage, STRATEGY_LABELS, type AppConfig, type Dataset, type LayoutRequest, type ParquetFile,
  type ParquetFileDetail, type StorageLayout, type Strategy,
} from "./api";
import { fmt, formatBytes, offsetOf } from "./explore";
import { Plot } from "./Plot";
import { estimateFiles, outline, partitionGrid, partitionMap } from "./storage";
import { codecLabel, DatasetPicker, ErrorBox, Field, isAbort, Loading, Stat } from "./ui";

interface Props {
  config: AppConfig;
  datasets: Dataset[];
  dataset: Dataset;
  onSelect: (id: string) => void;
  onChange: () => Promise<void>;
}

export function StorageManager({ config, datasets, dataset, onSelect, onChange }: Props) {
  return (
    <div className="stack">
      <section className="card card-head page-head">
        <div>
          <h2 className="title">Storage Manager</h2>
          <p className="muted">
            {fmt(dataset.duration_s)} s × {dataset.n_channels} channels · raw payload {formatBytes(dataset.raw_value_bytes)} ·
            all layouts {formatBytes(dataset.total_storage_bytes)}
          </p>
        </div>
        <DatasetPicker datasets={datasets} value={dataset.id} onChange={onSelect} />
      </section>
      <Layouts key={dataset.id} config={config} dataset={dataset} onChange={onChange} />
    </div>
  );
}

function Layouts({ config, dataset, onChange }: { config: AppConfig; dataset: Dataset; onChange: () => Promise<void> }) {
  const [layouts, setLayouts] = useState<StorageLayout[] | null>(null);
  const [selected, setSelected] = useState(dataset.layout_id);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      const list = await api.layouts(dataset.id);
      setLayouts(list);
      setSelected((s) => (list.some((l) => l.id === s) ? s : list[0].id));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [dataset.id]);

  useEffect(() => {
    reload();
  }, [reload]);

  const remove = async (layout: StorageLayout) => {
    setError(null);
    setConfirm(null);
    try {
      await api.deleteLayout(layout.id);
      await Promise.all([reload(), onChange()]);
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  if (!layouts) return error ? <ErrorBox message={error} onRetry={() => { setError(null); reload(); }} /> : <Loading label="Loading storage layouts…" />;
  const current = layouts.find((l) => l.id === selected) ?? layouts[0];

  return (
    <>
      {error && <ErrorBox message={error} />}
      <section className="card" aria-label="Storage layouts">
        <h2>Storage layouts <span className="count">{layouts.length}</span></h2>
        <div className="table-wrap tall">
          <table className="wide">
            <thead>
              <tr>
                <th>Layout</th><th>Strategy</th><th>Partition</th><th>Row group</th><th>Codec</th><th>Files</th>
                <th>Records</th><th>Size</th><th>Ratio</th><th>Ingestion</th><th>Created</th><th />
              </tr>
            </thead>
            <tbody>
              {layouts.map((l) => (
                <tr key={l.id} className={l.id === current.id ? "selected" : ""}>
                  <td>
                    <button type="button" className="link" onClick={() => setSelected(l.id)} aria-pressed={l.id === current.id}>
                      {l.name}
                    </button>
                    {l.primary && <span className="tag">Primary</span>}
                  </td>
                  <td>{STRATEGY_LABELS[l.strategy]}</td>
                  <td>
                    {[l.partition_duration_s !== null && `${fmt(l.partition_duration_s)} s`,
                      l.channels_per_partition !== null && `${l.channels_per_partition} ch`].filter(Boolean).join(" × ")}
                  </td>
                  <td>{fmt(l.row_group_size)}</td>
                  <td>{codecLabel(l)}</td>
                  <td>{fmt(l.file_count)}</td>
                  <td>{fmt(l.row_count)}</td>
                  <td>{formatBytes(l.storage_bytes)}</td>
                  <td>{fmt(l.compression_ratio, 2)}×</td>
                  <td>{fmt(l.ingestion_ms, 1)} ms</td>
                  <td>{new Date(l.created_at).toLocaleString()}</td>
                  <td>
                    {confirm === l.id ? (
                      <span className="actions">
                        <button type="button" className="danger" onClick={() => remove(l)}>Confirm delete</button>
                        <button type="button" className="secondary" onClick={() => setConfirm(null)}>Cancel</button>
                      </span>
                    ) : (
                      <button type="button" className="secondary" disabled={layouts.length === 1}
                        title={layouts.length === 1 ? "A dataset needs at least one layout" : undefined}
                        aria-label={`Delete ${l.name}`} onClick={() => setConfirm(l.id)}>
                        Delete
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="muted note">
          Compression ratio = raw measurement payload (float32 values) ÷ total Parquet file size. Higher means smaller storage.
        </p>
      </section>
      <div className="split">
        <LayoutForm config={config} dataset={dataset} onCreated={async (l) => {
          await Promise.all([reload(), onChange()]);
          setSelected(l.id);
        }} />
        <LayoutDetail key={current.id} dataset={dataset} layout={current} />
      </div>
    </>
  );
}

function LayoutForm({ config, dataset, onCreated }: { config: AppConfig; dataset: Dataset; onCreated: (l: StorageLayout) => Promise<void> }) {
  const [name, setName] = useState("");
  const [strategy, setStrategy] = useState<Strategy>("spatial");
  const [duration, setDuration] = useState(String(config.partition_duration_s));
  const [channels, setChannels] = useState(String(Math.min(config.channels_per_partition, dataset.n_channels)));
  const [rowGroup, setRowGroup] = useState(String(config.row_group_size));
  const [codec, setCodec] = useState(config.compression);
  const [level, setLevel] = useState(String(config.compression_level ?? config.compression_levels[config.compression]?.default ?? ""));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const range = config.compression_levels[codec];
  const estimate = estimateFiles(dataset, strategy, Number(duration), Number(channels));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body: LayoutRequest = { strategy, row_group_size: Number(rowGroup), compression: codec };
    if (name.trim()) body.name = name.trim();
    if (strategy !== "spatial") body.partition_duration_s = Number(duration);
    if (strategy !== "time") body.channels_per_partition = Number(channels);
    if (range && level !== "") body.compression_level = Number(level);
    setBusy(true);
    setError(null);
    try {
      const created = await api.createLayout(dataset.id, body);
      setName("");
      await onCreated(created);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const number = (label: string, value: string, set: (v: string) => void, step: string | number = 1) => (
    <Field label={label}>
      {(id) => <input id={id} type="number" step={step} value={value} onChange={(e) => set(e.target.value)} />}
    </Field>
  );

  return (
    <section className="card">
      <h2>Create storage layout</h2>
      <form className="stack" onSubmit={submit} noValidate aria-label="Create storage layout">
        <Field label="Layout name">
          {(id) => <input id={id} value={name} maxLength={120} placeholder="Automatic" onChange={(e) => setName(e.target.value)} />}
        </Field>
        <Field label="Partitioning strategy">
          {(id) => (
            <select id={id} value={strategy} onChange={(e) => setStrategy(e.target.value as Strategy)}>
              {(Object.keys(STRATEGY_LABELS) as Strategy[]).map((s) => <option key={s} value={s}>{STRATEGY_LABELS[s]}</option>)}
            </select>
          )}
        </Field>
        <div className="grid-fields">
          {strategy !== "spatial" && number("Time partition (s)", duration, setDuration, "any")}
          {strategy !== "time" && number("Channels per partition", channels, setChannels)}
          {number("Row group size", rowGroup, setRowGroup)}
          <Field label="Compression">
            {(id) => (
              <select id={id} value={codec} onChange={(e) => {
                setCodec(e.target.value);
                setLevel(String(config.compression_levels[e.target.value]?.default ?? ""));
              }}>
                {config.compression_codecs.map((c) => (
                  <option key={c} value={c}>{c === "none" ? "uncompressed" : c}</option>
                ))}
              </select>
            )}
          </Field>
          {range && (
            <Field label={`Compression level (${range.minimum}–${range.maximum})`}>
              {(id) => <input id={id} type="number" min={range.minimum} max={range.maximum} value={level} onChange={(e) => setLevel(e.target.value)} />}
            </Field>
          )}
        </div>
        <p className="muted">This layout will have about {fmt(estimate)} Parquet files.</p>
        {busy && <Loading label="Writing storage layout…" />}
        {error && <ErrorBox message={error} />}
        <button type="submit" disabled={busy}>Create layout</button>
      </form>
    </section>
  );
}

function LayoutDetail({ dataset, layout }: { dataset: Dataset; layout: StorageLayout }) {
  const [files, setFiles] = useState<ParquetFile[] | null>(null);
  const [index, setIndex] = useState(0);
  const [detail, setDetail] = useState<ParquetFileDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const c = new AbortController();
    api.layoutFiles(layout.id, c.signal).then(setFiles).catch((e) => !isAbort(e) && setError(errorMessage(e)));
    return () => c.abort();
  }, [layout.id]);

  useEffect(() => {
    const c = new AbortController();
    setDetail(null);
    setError(null);
    api.inspectFile(layout.id, index, c.signal).then(setDetail).catch((e) => !isAbort(e) && setError(errorMessage(e)));
    return () => c.abort();
  }, [layout.id, index]);

  const chart = useMemo(() => {
    if (!files) return null;
    const blocks = partitionMap(dataset, files);
    const focus = outline(blocks.filter((b) => b.index === index));
    return {
      data: [
        { type: "heatmap", ...partitionGrid(blocks, files), xgap: 2, ygap: 2, zauto: false, zmin: 0, zmax: Math.max(...files.map((f) => f.file_size / 1024)), colorscale: [[0, "#d7eef4"], [1, "#5aa9c2"]],
          colorbar: { title: { text: "KB" }, thickness: 10 },
          hovertemplate: "Partition %{customdata}<br>%{z:.1f} KB<extra></extra>" },
        { type: "scatter", mode: "lines", ...focus, line: { color: "#14212e", width: 3 }, hoverinfo: "skip", showlegend: false },
      ],
      layout: {
        margin: { l: 60, r: 10, t: 10, b: 45 },
        uirevision: layout.id,
        xaxis: { title: { text: "Time (s)" }, zeroline: false },
        yaxis: { title: { text: "Distance (m)" }, zeroline: false },
      },
    };
  }, [files, dataset, index, layout.id]);

  return (
    <section className="card" aria-label="Layout details">
      <h2>{layout.name}</h2>
      <p className="muted mono wrap">{layout.location}</p>
      {error && <ErrorBox message={error} />}
      {!files || !chart ? !error && <Loading label="Loading partitions…" /> : (
        <>
          <h3>Partition map</h3>
          <p className="muted">Each block is one Parquet file. Click a block to inspect it.</p>
          <Plot className="plot medium" label="Partition map" data={chart.data} layout={chart.layout}
            events={{ plotly_click: (e) => {
              const value = e.points?.[0]?.customdata;
              if (typeof value === "number") setIndex(value);
            } }} />
          <div className="grid-halves">
            <div className="table-wrap">
              <table aria-label="Layout files">
                <thead><tr><th>File</th><th>Time (s)</th><th>Channels</th><th>Size</th></tr></thead>
                <tbody>
                  {files.map((f) => (
                    <tr key={f.partition_index} className={f.partition_index === index ? "selected" : ""}>
                      <td><button type="button" className="link mono" onClick={() => setIndex(f.partition_index)}>
                        {f.path.split("/").pop()}
                      </button></td>
                      <td>{fmt(offsetOf(dataset, f.start_time), 4)}–{fmt(offsetOf(dataset, f.end_time), 4)}</td>
                      <td>{f.min_channel}–{f.max_channel}</td>
                      <td>{formatBytes(f.file_size)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div aria-label="Parquet file details" role="region">
              {!detail ? !error && <Loading label="Reading Parquet footer…" /> : (
                <>
                  <h4 className="mono">{detail.path.split("/").pop()}</h4>
                  <dl className="stats">
                    <Stat label="Rows" value={fmt(detail.num_rows)} />
                    <Stat label="Row groups" value={fmt(detail.num_row_groups)} />
                    <Stat label="Channels" value={`${detail.min_channel}–${detail.max_channel}`} />
                    <Stat label="Format" value={detail.format_version} />
                    <Stat label="Footer" value={formatBytes(detail.footer_bytes)} />
                  </dl>
                  <p className="muted mono wrap">{detail.start_time} – {detail.end_time}</p>
                  <div className="table-wrap">
                    <table>
                      <thead><tr><th>Column</th><th>Type</th><th>Codec</th><th>Encoded</th><th>Stored</th><th>Encoding</th></tr></thead>
                      <tbody>
                        {detail.columns.map((c) => (
                          <tr key={c.name}>
                            <td>{c.name}</td>
                            <td>{c.physical_type}</td>
                            <td>{c.compression}</td>
                            <td>{formatBytes(c.uncompressed_bytes)}</td>
                            <td>{formatBytes(c.compressed_bytes)}</td>
                            <td className="muted">{c.encodings.join(", ")}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
