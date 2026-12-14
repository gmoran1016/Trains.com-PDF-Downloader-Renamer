import { expect, test, type Page } from "@playwright/test";
import { desktopFixture } from "./fixtures";

function invoked(page: Page, command = "start_job") {
  return page.evaluate(
    (cmd) =>
      (window as any).__TRAINS_QA__.records.find((r: any) => r.command === cmd)
        ?.args,
    command,
  );
}
test("calendar opens a report PDF, reviews a deletion, exports CSV and repairs only the chosen month", async ({
  page,
}) => {
  await page.setViewportSize({ width: 640, height: 480 });
  await desktopFixture(page, { report: "library" });
  await page.goto("/");
  await page.getByRole("button", { name: "Export inventory CSV" }).click();
  await expect
    .poll(() => invoked(page, "export_report"))
    .toEqual({ id: "job-example", csv: true });
  await page
    .getByText(/deleted · D:|old.pdf/)
    .first()
    .click();
  await expect(page.getByText(/Previous SHA-256/)).toBeVisible();
  const calendar = page.locator(".issue-calendar");
  await calendar.getByRole("button", { name: /January 2024 · Owned/ }).click();
  await calendar.getByRole("button", { name: "Open PDF" }).click();
  await expect
    .poll(() => invoked(page, "open_local"))
    .toMatchObject({
      id: "job-example",
      path: "D:/Library/MRR/2024/January.pdf",
    });
  await calendar
    .getByRole("button", { name: /February 2024 · Damaged/ })
    .click();
  await calendar.getByRole("button", { name: "Repair issue" }).click();
  await expect
    .poll(() => invoked(page))
    .toMatchObject({
      kind: "download-missing",
      options: { prefix: "MRR", missing_by_year: { "2024": ["February"] } },
    });
});
for (const [name, action, reason] of [
  ["March", "Exclude this gap", "intentional"],
  ["April", "Return to missing list", "retry"],
  ["March", "Mark unavailable", "unavailable"],
]) {
  test("calendar " + action, async ({ page }) => {
    await desktopFixture(page, { report: "library", dark: true });
    await page.goto("/");
    const calendar = page.locator(".issue-calendar");
    await calendar
      .getByRole("button", { name: new RegExp(name + " 2024") })
      .click();
    await calendar.getByRole("button", { name: action }).click();
    await expect
      .poll(() => invoked(page))
      .toMatchObject({
        kind: "organize",
        options: {
          mode: "scan",
          library: true,
          gap_change: { prefix: "MRR", year: "2024", month: name, reason },
        },
      });
  });
}
test("compare catalog sends a publication and year range", async ({ page }) => {
  await desktopFixture(page, { report: "library" });
  await page.goto("/");
  await page.getByText("Compare with the online catalog").click();
  await page.getByLabel("Catalog publication").selectOption("CTT");
  await page.getByText("Coverage range and verification").click();
  await page.getByLabel("From year").fill("2008");
  await page.getByRole("button", { name: "Compare catalog" }).click();
  await expect
    .poll(() => invoked(page))
    .toMatchObject({
      kind: "organize",
      options: {
        mode: "scan",
        library: true,
        catalog_prefix: "CTT",
        start_year: 2008,
      },
    });
});
test("library warns about disconnected drives before scanning", async ({
  page,
}) => {
  await desktopFixture(page, { report: "library", offlineFolder: true });
  await page.goto("/");
  await expect(page.getByText(/reconnect the drive/)).toBeVisible();
  expect(await invoked(page)).toBeUndefined();
});
