import { test, expect } from "@playwright/test";
import { desktopFixture } from "./fixtures";
test("library scan is read-only and supports a year range", async ({
  page,
}) => {
  await desktopFixture(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Library", exact: true }).click();
  await page.getByLabel("Library folder", { exact: true }).fill("D:/Library");
  await page.getByText("Coverage range and verification").click();
  await page.getByLabel("From year").fill("1999");
  await page.getByRole("button", { name: "Scan library" }).click();
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          (window as any).__TRAINS_QA__.records.find(
            (r: any) => r.command === "start_job",
          )?.args,
      ),
    )
    .toMatchObject({
      kind: "organize",
      options: { mode: "scan", library: true, start_year: 1999 },
    });
});
test("preview respects copy and metadata settings", async ({ page }) => {
  await desktopFixture(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Organize", exact: true }).click();
  await page.getByLabel("Copy files and keep originals").check();
  await page.getByLabel("Update PDF metadata").uncheck();
  await page.getByRole("button", { name: "Preview changes" }).click();
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          (window as any).__TRAINS_QA__.records.find(
            (r: any) => r.command === "start_job",
          )?.args.options,
      ),
    )
    .toMatchObject({
      mode: "preview",
      preview_copy: true,
      stamp_metadata: false,
    });
});
test("pause and resume stay available alongside stop", async ({ page }) => {
  await desktopFixture(page, { outcome: "running" });
  await page.goto("/");
  await page.getByRole("button", { name: "Pause job" }).click();
  await page.getByRole("button", { name: "Resume job" }).click();
  await expect(page.getByRole("button", { name: "Stop job" })).toBeEnabled();
});

test("mixed library expands by year and sends only the chosen gap", async ({
  page,
}) => {
  await desktopFixture(page, { report: "library" });
  await page.goto("/");
  await page.getByText("MRR by year").click();
  await page.getByText(/2024 · 1 owned/).click();
  const year = page
    .locator("details.year-row")
    .filter({ hasText: "2024 · 1 owned" });
  await year.getByText("PDF metadata").click();
  await expect(year.getByText("Title · January issue")).toBeVisible();
  await page.getByRole("button", { name: "Open PDF" }).first().click();
  await page.getByText(/2024 · 2 of 2 selected/).click();
  await page
    .getByRole("checkbox", { name: "February 2024", exact: true })
    .uncheck();
  await page.screenshot({ path: "test-results/library-results.png" });
  await page.getByRole("button", { name: "Download Missing" }).click();
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          (window as any).__TRAINS_QA__.records.find(
            (r: any) => r.command === "start_job",
          )?.args,
      ),
    )
    .toMatchObject({
      kind: "download-missing",
      options: {
        prefix: "MRR",
        missing_by_year: { "2024": ["March"] },
        include_specials: false,
      },
    });
});
test("search and download a subset from the track catalog and reopen history", async ({
  page,
}) => {
  await desktopFixture(page, { report: "catalog" });
  await page.goto("/");
  await page.getByLabel("Search report").fill("valley");
  await page.getByRole("button", { name: "Select matches" }).click();
  await page.getByRole("button", { name: "Download selection (1)" }).click();
  expect(
    await page.evaluate(
      () =>
        (window as any).__TRAINS_QA__.records.find(
          (r: any) => r.command === "repeat_job",
        )?.args,
    ),
  ).toMatchObject({ urls: ["https://www.trains.com/yard/"] });
  await page.getByRole("button", { name: "History" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("Mountain loop")).toBeVisible();
  await dialog.getByRole("button", { name: "Export report" }).click();
  await expect
    .poll(() =>
      page.evaluate(() =>
        (window as any).__TRAINS_QA__.records.some(
          (r: any) => r.command === "export_report",
        ),
      ),
    )
    .toBe(true);
});
test("account verification is explicit and cache clearing moved into Settings", async ({
  page,
}) => {
  await desktopFixture(page);
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Clear cache" })).toHaveCount(
    0,
  );
  await page.getByRole("button", { name: "Settings" }).click();
  await expect(page.getByRole("button", { name: "Clear cache" })).toBeVisible();
  await page.getByRole("button", { name: "Verify session" }).click();
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          (window as any).__TRAINS_QA__.records.find(
            (r: any) => r.command === "start_job",
          )?.args,
      ),
    )
    .toEqual({ kind: "account", options: { action: "check" } });
});
