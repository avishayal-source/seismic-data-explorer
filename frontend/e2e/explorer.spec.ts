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
