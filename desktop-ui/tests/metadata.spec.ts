import { expect, test, type Page } from "@playwright/test";
import { desktopFixture } from "./fixtures";

function job(page: Page) {
  return page.evaluate(
    () =>
      (window as any).__TRAINS_QA__.records.find(
        (r: any) => r.command === "start_job",
      )?.args,
  );
}

test("check metadata from Library without an earlier scan", async ({
  page,
}) => {
  await desktopFixture(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Library", exact: true }).click();
  await page.getByRole("button", { name: "Check metadata" }).click();
  await expect
    .poll(() => job(page))
    .toMatchObject({
      kind: "organize",
      options: { library: true, mode: "audit" },
    });
});

for (const restore of [false, true]) {
  const action = restore ? "Restore" : "Repair";
  test(
    action + " only explicitly confirmed metadata rows",
    async ({ page }) => {
      await page.setViewportSize({ width: 640, height: 480 });
      await desktopFixture(page, { report: "metadata", dark: restore });
      await page.goto("/");
      const panel = page.getByRole("region", { name: "Metadata health" });
      if (restore)
        await panel.getByRole("button", { name: /View backups/ }).click();
      const row = panel.getByRole("article").filter({
        hasText: restore ? "February.pdf" : "January.pdf",
      });
      await expect(
        row.getByRole("columnheader", {
          name: restore ? "After restore" : "After repair",
        }),
      ).toBeVisible();
      await expect(row.locator(".metadata-change").first()).toHaveText(
        restore ? "Missing" : "January issue",
      );
      await expect(
        panel.getByRole("button", { name: action + " selected (0)" }),
      ).toBeDisabled();
      await panel.getByRole("button", { name: "Select eligible (1)" }).click();
      await expect(row.getByRole("checkbox")).toBeChecked();
      const selected = panel.getByRole("button", {
        name: action + " selected (1)",
      });
      await selected.click();
      const dialog = page.getByRole("dialog");
      await dialog.getByRole("button", { name: "Cancel" }).click();
      expect(await job(page)).toBeUndefined();
      await selected.click();
      await dialog.getByRole("button", { name: action + " 1 PDF" }).click();
      await expect
        .poll(() => job(page))
        .toMatchObject({
          kind: "organize",
          options: {
            library: true,
            mode: action.toLowerCase(),
            metadata_preview: "2026-12-14T01:00:00+00:00",
            metadata_selection: [restore ? 1 : 0],
          },
        });
    },
  );
}

test("partial metadata previews and changed library paths cannot apply edits", async ({
  page,
}) => {
  await desktopFixture(page, { report: "metadata", incomplete: true });
  await page.goto("/");
  const panel = page.getByRole("region", { name: "Metadata health" });
  await expect(panel.getByRole("checkbox")).toBeDisabled();
  await page
    .getByLabel("Library folder", { exact: true })
    .fill("D:/New folder");
  await expect(panel.getByRole("table")).toHaveCount(0);
  expect(await job(page)).toBeUndefined();
});
