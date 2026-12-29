export type View = "explorer" | "storage" | "performance";

export interface Route {
  view: View;
  dataset: string | null;
}

export function parseRoute(hash: string): Route {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (parts[0] === "storage" || parts[0] === "performance" || parts[0] === "explorer") {
    return { view: parts[0], dataset: parts[1] ?? null };
  }
  return { view: "explorer", dataset: parts[0] ?? null };
}

export const routeHash = (view: View, dataset: string | null) => `#/${view}${dataset ? `/${dataset}` : ""}`;
