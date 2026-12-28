declare module "plotly.js-dist-min" {
  type Obj = Record<string, unknown>;
  export interface PlotElement extends HTMLDivElement {
    on(event: string, handler: (payload: any) => void): void;
    removeAllListeners(event?: string): void;
  }
  const Plotly: {
    react(el: HTMLElement, data: Obj[], layout: Obj, config?: Obj): Promise<PlotElement>;
    purge(el: HTMLElement): void;
    Plots: { resize(el: HTMLElement): void };
  };
  export default Plotly;
}
