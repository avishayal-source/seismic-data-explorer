import { useId, type ReactNode } from "react";
import { STRATEGY_LABELS, type Dataset, type StorageLayout } from "./api";
import { fmt } from "./explore";

export function Field({ label, hint, children }: { label: string; hint?: string; children: (id: string) => ReactNode }) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children(id)}
      {hint && <small>{hint}</small>}
    </div>
  );
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="error" role="alert">
      <span>{message}</span>
      {onRetry && (
        <button type="button" className="secondary" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}

export function Loading({ label }: { label: string }) {
  return (
    <div className="loading" role="status">
      <span className="spinner" aria-hidden />
      {label}
    </div>
  );
}

export function Stat({ label, value, testId }: { label: string; value: ReactNode; testId?: string }) {
  return (
    <div className="stat">
      <dt>{label}</dt>
      <dd data-testid={testId}>{value}</dd>
    </div>
  );
}

export function DatasetPicker({ datasets, value, onChange }: { datasets: Dataset[]; value: string; onChange: (id: string) => void }) {
  return (
    <Field label="Dataset">
      {(id) => (
        <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
          {datasets.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name} ({d.id.slice(0, 8)})
            </option>
          ))}
        </select>
      )}
    </Field>
  );
}

export function describeLayout(l: Pick<StorageLayout, "strategy" | "partition_duration_s" | "channels_per_partition" | "compression" | "compression_level">) {
  const parts = [];
  if (l.partition_duration_s !== null) parts.push(`${fmt(l.partition_duration_s)} s`);
  if (l.channels_per_partition !== null) parts.push(`${l.channels_per_partition} ch`);
  return `${STRATEGY_LABELS[l.strategy]} (${parts.join(" × ")}) · ${codecLabel(l)}`;
}

export const codecLabel = (l: { compression: string; compression_level: number | null }) =>
  (l.compression === "none" ? "uncompressed" : l.compression) + (l.compression_level !== null ? ` level ${l.compression_level}` : "");

export const isAbort = (e: unknown) => e instanceof DOMException && e.name === "AbortError";
