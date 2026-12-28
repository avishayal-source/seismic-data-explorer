import { useState, type FormEvent } from "react";
import { api, errorMessage, type AppConfig, type Dataset, type GeneratorParams, type Source } from "./api";
import { fmt } from "./explore";
import { ErrorBox, Field, Loading } from "./ui";

type NumericKey = Exclude<keyof GeneratorParams, "name" | "event_type">;

const BASIC: [NumericKey, string][] = [
  ["duration_s", "Duration (s)"],
  ["sampling_frequency_hz", "Sampling rate (Hz)"],
  ["n_channels", "Channels"],
  ["channel_spacing_m", "Spacing (m)"],
  ["noise_std", "Noise level"],
  ["seed", "Random seed"],
];

const SIGNAL: [NumericKey, string][] = [
  ["sine_amplitude", "Sine amplitude"],
  ["sine_frequency_hz", "Sine frequency (Hz)"],
  ["event_count", "Events"],
  ["event_amplitude", "Event amplitude"],
  ["event_frequency_hz", "Event frequency (Hz)"],
  ["propagation_velocity_m_s", "Velocity (m/s)"],
];

const NUMERIC = [...BASIC, ...SIGNAL];

interface Props {
  config: AppConfig;
  pending: Source[];
  onGenerated: () => Promise<void>;
  onImported: (dataset: Dataset) => Promise<void>;
}

export function CreatePanel({ config, pending, onGenerated, onImported }: Props) {
  const defaults = config.generator_defaults;
  const [name, setName] = useState(defaults.name);
  const [eventType, setEventType] = useState(defaults.event_type);
  const [values, setValues] = useState<Record<NumericKey, string>>(
    () => Object.fromEntries(NUMERIC.map(([k]) => [k, String(defaults[k])])) as Record<NumericKey, string>,
  );
  const [partition, setPartition] = useState(String(config.partition_duration_s));
  const [rowGroup, setRowGroup] = useState(String(config.row_group_size));
  const [compression, setCompression] = useState(config.compression);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const parse = <K extends string>(entries: [K, string, string][]) => {
    const out = {} as Record<K, number>;
    for (const [key, label, raw] of entries) {
      const n = Number(raw);
      if (raw.trim() === "" || !Number.isFinite(n)) throw new Error(`${label} must be a number.`);
      out[key] = n;
    }
    return out;
  };

  const run = async (label: string, action: () => Promise<void>) => {
    setBusy(label);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const generate = (event: FormEvent) => {
    event.preventDefault();
    run("Generating raw data…", async () => {
      const numbers = parse(NUMERIC.map(([k, label]) => [k, label, values[k]]));
      await api.generate({ ...numbers, name, event_type: eventType });
      await onGenerated();
    });
  };

  const importSource = (source: Source) =>
    run(`Importing ${source.name}…`, async () => {
      const numbers = parse([
        ["partition_duration_s", "Partition length", partition],
        ["row_group_size", "Row group size", rowGroup],
      ]);
      const dataset = await api.importSource({ source_id: source.id, compression, ...numbers });
      await onImported(dataset);
    });

  const input = ([key, label]: [NumericKey, string]) => (
    <Field key={key} label={label}>
      {(id) => (
        <input
          id={id}
          type="number"
          step="any"
          value={values[key]}
          onChange={(e) => setValues({ ...values, [key]: e.target.value })}
        />
      )}
    </Field>
  );

  const total = Math.round(Number(values.duration_s) * Number(values.sampling_frequency_hz)) * Number(values.n_channels);

  return (
    <div className="stack">
      <section className="card">
        <h2>Generate synthetic data</h2>
        <form className="stack" onSubmit={generate} noValidate aria-label="Generate synthetic data">
          <Field label="Dataset name">
            {(id) => <input id={id} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />}
          </Field>
          <div className="grid-fields">{BASIC.map(input)}</div>
          <details>
            <summary>Signal and events</summary>
            <Field label="Event type">
              {(id) => (
                <select id={id} value={eventType} onChange={(e) => setEventType(e.target.value as typeof eventType)}>
                  <option value="propagating">Propagating waves</option>
                  <option value="localized">Localized events</option>
                </select>
              )}
            </Field>
            <div className="grid-fields">{SIGNAL.map(input)}</div>
          </details>
          <p className={total > config.max_generated_samples ? "warn" : "muted"}>
            {Number.isFinite(total) ? `${fmt(total)} values` : "Incomplete parameters"} · limit{" "}
            {fmt(config.max_generated_samples)}
          </p>
          <button type="submit" disabled={busy !== null}>
            Generate
          </button>
        </form>
      </section>

      {(busy || error) && (busy ? <Loading label={busy} /> : <ErrorBox message={error!} />)}

      <section className="card">
        <h2>Import</h2>
        {pending.length === 0 ? (
          <p className="muted">Generate synthetic data to import it into Parquet storage.</p>
        ) : (
          <div className="stack">
            <div className="grid-fields">
              <Field label="Partition length (s)">
                {(id) => <input id={id} type="number" step="any" value={partition} onChange={(e) => setPartition(e.target.value)} />}
              </Field>
              <Field label="Row group size">
                {(id) => <input id={id} type="number" step={1} value={rowGroup} onChange={(e) => setRowGroup(e.target.value)} />}
              </Field>
              <Field label="Compression">
                {(id) => (
                  <select id={id} value={compression} onChange={(e) => setCompression(e.target.value)}>
                    {config.compression_codecs.map((c) => (
                      <option key={c}>{c}</option>
                    ))}
                  </select>
                )}
              </Field>
            </div>
            <ul className="pending">
              {pending.map((s) => (
                <li key={s.id}>
                  <div>
                    <strong>{s.name}</strong>
                    <small>
                      {fmt(s.metadata.n_samples)} samples × {fmt(s.metadata.n_channels)} channels
                    </small>
                  </div>
                  <button type="button" disabled={busy !== null} onClick={() => importSource(s)} aria-label={`Import ${s.name}`}>
                    Import
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
    </div>
  );
}
