import { useCallback, useEffect, useState } from "react";
import { api, errorMessage, type AppConfig, type Dataset, type Source } from "./api";
import { CreatePanel } from "./CreatePanel";
import { Explorer } from "./Explorer";
import { fmt, formatBytes } from "./explore";
import { ErrorBox, Loading } from "./ui";

export function App() {
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [sources, setSources] = useState<Source[]>([]);
  const [selected, setSelected] = useState<string | null>(() => location.hash.slice(1) || null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const [nextDatasets, nextSources] = await Promise.all([api.datasets(), api.sources()]);
    setDatasets(nextDatasets);
    setSources(nextSources);
    return nextDatasets;
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      await api.health();
      const [nextConfig, list] = await Promise.all([api.config(), refresh()]);
      setConfig(nextConfig);
      setSelected((current) => (list.some((d) => d.id === current) ? current : (list[0]?.id ?? null)));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [refresh]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (selected) history.replaceState(null, "", `#${selected}`);
  }, [selected]);

  return (
    <>
      <header className="topbar">
        <h1>Seismic Data Explorer</h1>
        <span className={`status ${error ? "bad" : loading ? "" : "good"}`}>
          {error ? "Unavailable" : loading ? "Connecting" : "Connected"}
        </span>
      </header>
      {loading ? (
        <main className="center">
          <Loading label="Loading datasets…" />
        </main>
      ) : error || !config ? (
        <main className="center">
          <ErrorBox message={error ?? "Missing configuration."} onRetry={load} />
        </main>
      ) : (
        <div className="layout">
          <aside className="sidebar stack">
            <section className="card">
              <h2>
                Datasets <span className="count">{datasets.length}</span>
              </h2>
              {datasets.length === 0 ? (
                <p className="muted">No datasets yet. Generate and import one to begin.</p>
              ) : (
                <ul className="dataset-list" aria-label="Datasets">
                  {datasets.map((d) => (
                    <li key={d.id}>
                      <button
                        type="button"
                        aria-current={d.id === selected}
                        onClick={() => setSelected(d.id)}
                      >
                        <strong>{d.name}</strong>
                        <small>
                          {fmt(d.duration_s)} s · {d.n_channels} ch · {formatBytes(d.storage_bytes)}
                        </small>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </section>
            <CreatePanel
              config={config}
              pending={sources.filter((s) => !s.dataset_id)}
              onGenerated={async () => {
                await refresh();
              }}
              onImported={async (dataset) => {
                await refresh();
                setSelected(dataset.id);
              }}
            />
          </aside>
          <main className="content">
            {selected ? (
              <Explorer key={selected} id={selected} limit={config.max_query_samples} />
            ) : (
              <section className="card empty">
                <h2>Nothing to explore yet</h2>
                <p className="muted">Use the generator to create synthetic seismic data, then import it.</p>
              </section>
            )}
          </main>
        </div>
      )}
    </>
  );
}
