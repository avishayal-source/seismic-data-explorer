import { expect, test, type Page } from "@playwright/test";

const plotData = (page: Page, label: string) =>
  page.getByRole("img", { name: label }).evaluate((el: any) => {
    const trace = el.data?.[0];
    return trace && { x: trace.x.length, y: trace.y.length, first: trace.y[0], z0: trace.z?.[0]?.slice(0, 5) };
  });

test("generate, import and explore a dataset", async ({ page }) => {
  const external: string[] = [];
  const errors: string[] = [];
  page.on("request", (r) => {
    if (/^https?:/.test(r.url()) && !r.url().startsWith("http://127.0.0.1")) external.push(r.url());
  });
  page.on("pageerror", (e) => errors.push(e.message));

  await page.goto("/");
  await expect(page.getByText("Nothing to explore yet")).toBeVisible();

  // Generator validation from the backend.
  await page.getByLabel("Channels").fill("0");
  await page.getByRole("button", { name: "Generate" }).click();
  await expect(page.getByRole("alert")).toContainText("n_channels");

  await page.getByLabel("Dataset name").fill("E2E survey");
  await page.getByLabel("Duration (s)").fill("6");
  await page.getByLabel("Channels").fill("20");
  await page.getByRole("button", { name: "Generate" }).click();
  await page.getByLabel("Partition length (s)").fill("1");
  await page.getByRole("button", { name: "Import E2E survey" }).click();

  const meta = page.getByRole("region", { name: "Dataset metadata" });
  await expect(meta.getByRole("heading", { name: "E2E survey" })).toBeVisible();
  await expect(page.getByTestId("file-count")).toHaveText("6");
  await expect(page.getByTestId("stat-returned")).toHaveText("12,000");
  await expect.poll(() => plotData(page, "Time-distance heatmap")).toMatchObject({ x: 600, y: 20 });
  await expect.poll(() => plotData(page, "Channel waveform")).toMatchObject({ x: 600, y: 600 });

  // Narrow the range to one partition and five channels.
  await page.getByLabel("Start time (s)").fill("2");
  await page.getByLabel("End time (s)").fill("2.99");
  await page.getByLabel("Start distance (m)").fill("50");
  await page.getByLabel("End distance (m)").fill("90");
  await page.getByRole("button", { name: "Apply range" }).click();
  await expect(page.getByTestId("stat-returned")).toHaveText("500");
  await expect(page.getByTestId("stat-files")).toHaveText("1 / 6");
  await expect.poll(() => plotData(page, "Time-distance heatmap")).toMatchObject({ x: 100, y: 5, first: 50 });

  await page.getByLabel("Channel", { exact: true }).selectOption("5");
  await expect(page.getByTestId("active-channel")).toHaveText("5");
  const heat = await plotData(page, "Time-distance heatmap");
  await expect.poll(async () => (await plotData(page, "Channel waveform")).first).toBe(heat.z0[0]);

  // Empty, invalid and client-side error states.
  await page.getByLabel("Start time (s)").fill("100");
  await page.getByLabel("End time (s)").fill("110");
  await page.getByRole("button", { name: "Apply range" }).click();
  await expect(page.getByText("No measurements in this range")).toBeVisible();
  await expect(page.getByTestId("stat-returned")).toHaveText("0");

  await page.getByLabel("End time (s)").fill("1");
  await page.getByRole("button", { name: "Apply range" }).click();
  await expect(page.getByRole("alert")).toContainText("Start time must not be after end time");

  await page.getByRole("button", { name: "Full dataset" }).click();
  await expect(page.getByTestId("stat-returned")).toHaveText("12,000");

  // A duplicate generation is rejected by the backend.
  await page.getByRole("button", { name: "Generate" }).click();
  await expect(page.getByRole("alert")).toContainText("Identical data");

  // A dataset larger than the query limit opens trimmed and reports the limit.
  await page.getByLabel("Dataset name").fill("Large survey");
  await page.getByLabel("Duration (s)").fill("40");
  await page.getByRole("button", { name: "Generate" }).click();
  await page.getByRole("button", { name: "Import Large survey" }).click();
  await expect(page.getByTestId("stat-returned")).toHaveText("60,000");
  await page.getByRole("button", { name: "Full dataset" }).click();
  await expect(page.getByRole("alert")).toContainText("above the limit");

  await page.getByRole("list", { name: "Datasets" }).getByText("E2E survey").click();
  await expect(page.getByTestId("stat-returned")).toHaveText("12,000");

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }

  expect(external).toEqual([]);
  expect(errors).toEqual([]);
});

test("create storage layouts and benchmark them", async ({ page, request }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const source = await (await request.post("/api/sources/generate", {
    data: { name: "Layout survey", duration_s: 4, n_channels: 16, seed: 77 },
  })).json();
  const dataset = await (await request.post("/api/datasets/import", { data: { source_id: source.id, partition_duration_s: 1 } })).json();

  await page.goto(`/#/storage/${dataset.id}`);
  await expect(page.getByRole("heading", { name: "Storage Manager" })).toBeVisible();
  const layouts = page.getByRole("region", { name: "Storage layouts" });
  await expect(layouts.locator("tbody tr")).toHaveCount(1);

  await page.getByLabel("Layout name").fill("Spatial eight");
  await page.getByLabel("Partitioning strategy").selectOption("spatial");
  await page.getByLabel("Channels per partition").fill("8");
  await page.getByLabel("Compression", { exact: true }).selectOption("snappy");
  await expect(page.getByLabel(/Compression level/)).toHaveCount(0);
  await page.getByRole("button", { name: "Create layout" }).click();
  await expect(layouts.locator("tbody tr")).toHaveCount(2);
  const files = page.getByRole("table", { name: "Layout files" });
  await expect(files.locator("tbody tr")).toHaveCount(2);

  await files.getByRole("button", { name: "partition-00001.parquet" }).click();
  const detail = page.getByRole("region", { name: "Parquet file details" });
  await expect(detail).toContainText("partition-00001.parquet");
  await expect(detail).toContainText("8–15");
  await expect(detail).toContainText("SNAPPY");
  await expect.poll(() => page.getByRole("img", { name: "Partition map" }).evaluate((el: any) => el.data?.[0]?.z.length)).toBe(2);

  await page.getByLabel("Layout name").fill("Grid");
  await page.getByLabel("Partitioning strategy").selectOption("time_spatial");
  await page.getByLabel("Time partition (s)").fill("1");
  await page.getByLabel("Compression", { exact: true }).selectOption("zstd");
  await page.getByLabel(/Compression level/).fill("3");
  await page.getByRole("button", { name: "Create layout" }).click();
  await expect(files.locator("tbody tr")).toHaveCount(8);

  await page.getByLabel("Channels per partition").fill("0");
  await page.getByRole("button", { name: "Create layout" }).click();
  await expect(page.getByRole("alert")).toContainText("channels_per_partition");

  await page.getByRole("link", { name: "Performance Lab" }).click();
  await expect(page.getByRole("group", { name: "Storage layouts" }).getByRole("checkbox")).toHaveCount(3);
  await page.getByLabel("Repetitions").fill("2");
  await page.getByLabel("Benchmark name").fill("E2E bench");
  await page.getByRole("button", { name: "Run benchmark" }).click();
  await expect(page.getByTestId("correctness")).toHaveText("All 15 results correct");
  await expect(page.getByRole("table", { name: "Latency comparison" }).locator("tbody tr")).toHaveCount(15);
  await expect.poll(() => page.getByRole("img", { name: "Query latency chart" }).evaluate((el: any) => el.data?.length)).toBe(3);

  await page.getByLabel("Repetitions").fill("1");
  await page.getByLabel("Benchmark name").fill("Second bench");
  await page.getByRole("button", { name: "Run benchmark" }).click();
  const results = page.getByRole("region", { name: "Benchmark results" });
  await expect(results).toContainText("Second bench");
  await page.getByRole("list", { name: "Benchmark history" }).getByText("E2E bench").click();
  await expect(results).toContainText("E2E bench");
  await expect(results).toContainText("2 repetitions");

  await page.getByRole("link", { name: "Explorer" }).click();
  await expect(page.getByTestId("stat-returned")).toHaveText("6,400");
  await page.getByLabel("Storage layout").selectOption({ index: 1 });
  await expect(page.getByTestId("stat-files")).toHaveText("2 / 2");
  await expect(page.getByTestId("stat-returned")).toHaveText("6,400");

  await page.getByRole("link", { name: "Storage Manager" }).click();
  await page.getByRole("button", { name: "Delete Grid" }).click();
  await page.getByRole("button", { name: "Confirm delete" }).click();
  await expect(layouts.locator("tbody tr")).toHaveCount(2);

  await page.setViewportSize({ width: 390, height: 900 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.getByRole("link", { name: "Performance Lab" }).click();
  await expect(results).toContainText("Second bench");
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  expect(errors).toEqual([]);
});
