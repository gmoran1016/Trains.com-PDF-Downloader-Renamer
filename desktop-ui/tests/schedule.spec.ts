import { expect, test } from "@playwright/test";
import { desktopFixture } from "./fixtures";

test("automatic downloads and Windows startup require an explicit save", async ({
  page,
}) => {
  await page.setViewportSize({ width: 640, height: 480 });
  await desktopFixture(page, { launchAtLogin: false });
  await page.goto("/");
  const settings = page.getByRole("button", { name: "Settings", exact: true });
  const frequency = page.getByRole("combobox", {
    name: "Check for new issues",
  });
  const startup = page.getByRole("checkbox", {
    name: "Start minimized when I sign in to Windows",
  });
  await settings.click();
  await expect(frequency).toHaveValue("off");
  await expect(startup).not.toBeChecked();
  await frequency.selectOption("weekly");
  await startup.check();
  await expect(page.getByText(/first check runs in one week/)).toBeVisible();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await settings.click();
  await expect(frequency).toHaveValue("off");
  await expect(startup).not.toBeChecked();
  await frequency.selectOption("monthly");
  await startup.check();
  await expect(page.getByText(/first check runs in one month/)).toBeVisible();
  await expect(page.getByText(/12 latest dated issues/)).toContainText(
    "including dated specials",
  );
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  const saved = await page.evaluate(() =>
    (window as any).__TRAINS_QA__.records.filter(
      (record: any) =>
        record.command === "update_settings" &&
        "sync_frequency" in record.args.changes,
    ),
  );
  expect(saved).toHaveLength(1);
  expect(saved[0].args).toMatchObject({
    changes: { sync_frequency: "monthly", headless: false },
    launchAtLogin: true,
  });
});

test("failed save leaves scheduled downloads off", async ({ page }) => {
  await desktopFixture(page, { failSetting: "sync_frequency" });
  await page.goto("/");
  const settings = page.getByRole("button", { name: "Settings", exact: true });
  await settings.click();
  const frequency = page.getByLabel("Check for new issues", { exact: true });
  await expect(page.getByText(/sign in to Windows/)).toHaveCount(0);
  await frequency.selectOption("monthly");
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("dialog").getByRole("alert")).toContainText(
    "could not be saved",
  );
  await page.keyboard.press("Escape");
  await settings.click();
  await expect(frequency).toHaveValue("off");
});

test("idle scheduled checks show reminders and offer the tray on close", async ({
  page,
}) => {
  await desktopFixture(page, { schedule: true });
  await page.goto("/");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await expect(
    page.getByLabel("Check for new issues", { exact: true }),
  ).toHaveValue("weekly");
  await expect(page.getByText(/Next check on/)).toContainText(
    "Sign in to Trains.com",
  );
  await page.keyboard.press("Escape");
  await page.evaluate(() => (window as any).__TRAINS_QA__.emitClose());
  const dialog = page.getByRole("dialog", {
    name: "Keep automatic downloads running?",
  });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Minimize to Tray" }).click();
  await expect(dialog).not.toBeVisible();
  expect(
    await page.evaluate(() =>
      (window as any).__TRAINS_QA__.records.some(
        (record: any) =>
          record.command === "close_action" && record.args.choice === "tray",
      ),
    ),
  ).toBe(true);
});
