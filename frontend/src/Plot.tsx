import Plotly, { type PlotElement } from "plotly.js-dist-min";
import { useEffect, useRef } from "react";

type Obj = Record<string, unknown>;

interface Props {
  data: Obj[];
  layout: Obj;
  label: string;
  className?: string;
  events?: Record<string, (payload: any) => void>;
}

const CONFIG = {
  responsive: true,
  displaylogo: false,
  topojsonURL: "/",
  modeBarButtonsToRemove: ["lasso2d", "select2d", "autoScale2d"],
};

export function Plot({ data, layout, label, className, events }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const handlers = useRef(events);
  handlers.current = events;
  const chain = useRef<Promise<unknown>>(Promise.resolve());

  useEffect(() => {
    const el = ref.current!;
    chain.current = chain.current.then(async () => {
      const plot: PlotElement = await Plotly.react(el, data, layout, CONFIG);
      for (const name of Object.keys(handlers.current ?? {})) {
        plot.removeAllListeners(name);
        plot.on(name, (payload) => handlers.current?.[name]?.(payload));
      }
    });
  }, [data, layout]);

  useEffect(() => {
    const el = ref.current!;
    const observer = new ResizeObserver(() => {
      chain.current = chain.current.then(() => {
        if (el.isConnected && el.classList.contains("js-plotly-plot")) Plotly.Plots.resize(el);
      });
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      chain.current = chain.current.then(() => Plotly.purge(el));
    };
  }, []);

  return <div ref={ref} className={className} role="img" aria-label={label} />;
}
