import { expect, test } from "@playwright/test";
import { desktopFixture } from "./fixtures";

test("local scan uses the selected track plan folder without download options", async ({
  page,
}) => {
  await desktopFixture(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Track Plans", exact: true }).click();
  const folder = page.getByLabel("Track-plan save folder", { exact: true });
  const scan = page.getByRole("button", { name: "Scan local plans" });
  await folder.fill("");
  await expect(scan).toBeDisabled();
  await folder.fill("D:/Other plans");
  await scan.click();
  await expect(scan).toBeDisabled();
  expect(
    await page.evaluate(
      () =>
        (window as any).__TRAINS_QA__.records.find(
          (r: any) => r.command === "start_job",
        )?.args,
    ),
  ).toEqual({ kind: "track-plans", options: { library_scan: true } });
});

test("local plan search, exact copies, first-page previews and PDF opening", async ({
  page,
}) => {
  await desktopFixture(page, { report: "plans", dark: true });
  await page.setViewportSize({ width: 640, height: 480 });
  await page.goto("/");
  const library = page.getByRole("region", { name: "Track plan library" });
  const rows = library.getByRole("article");
  await expect(rows).toHaveCount(12);
  await library.getByRole("button", { name: "Next" }).click();
  await expect(rows).toHaveCount(1);
  await library.getByLabel("Layout dimensions").fill("4x8");
  await expect(rows).toHaveCount(2);
  await library.getByLabel("Layout dimensions").fill("4 by 8 feet");
  await expect(rows).toHaveCount(2);
  const scale = library.getByRole("combobox", { name: "Scale" });
  await scale.selectOption("N");
  await expect(library.getByText("No matching plans")).toBeVisible();
  await library.getByLabel("Layout dimensions").clear();
  await expect(rows).toHaveCount(11);
  await scale.selectOption("");
  await library.getByLabel("Duplicates only").check();
  await expect(rows).toHaveCount(2);
  const preview = rows
    .last()
    .getByRole("img", { name: "First page of Valley Junction" });
  await preview.scrollIntoViewIfNeeded();
  await expect
    .poll(() => preview.evaluate((img: HTMLImageElement) => img.naturalWidth))
    .toBeGreaterThan(0);
  const query = library.getByLabel("Title or filename");
  await query.fill("valley");
  await expect(rows).toHaveCount(2);
  await query.fill("copy");
  await expect(rows).toHaveCount(1);
  await expect(rows.getByText("Identical to yard.pdf")).toBeVisible();
  await rows.getByRole("button", { name: "Open PDF" }).click();
  expect(
    await page.evaluate(
      () =>
        (window as any).__TRAINS_QA__.records.find(
          (r: any) => r.command === "open_local",
        )?.args,
    ),
  ).toEqual({ id: "job-example", path: "D:/Track plans/copy.pdf" });
  await page
    .getByLabel("Track-plan save folder", { exact: true })
    .fill("D:/Other plans");
  await expect(rows).toHaveCount(0);
});
