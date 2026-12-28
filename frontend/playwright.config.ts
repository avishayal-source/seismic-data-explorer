import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.SDE_E2E_PORT ?? 8765);
const python = process.env.SDE_PYTHON ?? "../.venv/bin/python";

export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  timeout: 60_000,
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    ...devices["Desktop Chrome"],
    viewport: { width: 1440, height: 1000 },
  },
  webServer: {
    command: `npm run build && exec ${python} ../scripts/e2e-server.py ${port}`,
    url: `http://127.0.0.1:${port}/api/health`,
    timeout: 120_000,
    reuseExistingServer: false,
    gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
  },
});
