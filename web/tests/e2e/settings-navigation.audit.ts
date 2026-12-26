// Modified by the Gradus project, 2026.
import { expect, test, type Page } from "@playwright/test";

/** The account of these tests is an administrator; from here on the app takes it for an ordinary one. */
async function asOrdinaryAccount(page: Page): Promise<void> {
  const status = await (await page.request.get("/api/auth/status")).json();
  await page.route(
    url => url.pathname === "/api/auth/status",
    route => route.fulfill({ json: { ...status, role: "user", is_admin: false } }),
  );
}

async function openAccountMenu(page: Page): Promise<void> {
  await page.getByRole("button", { name: /^Account menu: / }).click();
  await expect(page.getByRole("menuitem", { name: "Settings" })).toBeVisible();
}

test("on a phone every settings section opens from the list and fits the screen", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/settings");
  const sections = page.getByRole("tablist", { name: "Settings sections" }).getByRole("tab");
  await expect(sections.first()).toBeVisible();
  const names = await sections.allInnerTexts();
  expect(names).toContain("Appearance");

  for (const name of names) {
    await sections.filter({ hasText: name }).click();
    await expect(page.getByRole("heading", { level: 1, name, exact: true })).toBeVisible();
    // The document is clipped on a phone, so its width says nothing: what matters is where the content ends.
    // Code samples are left out, because they scroll by themselves.
    const right = await page
      .getByRole("tabpanel")
      .evaluate(panel =>
        Math.max(...[...panel.querySelectorAll("*:not(pre, pre *)")].map(e => e.getBoundingClientRect().right)),
      );
    expect(right, `${name} runs off the screen`).toBeLessThanOrEqual(391);
    await page.getByRole("button", { name: "Back to settings" }).click();
  }
});

test("only an administrator is offered the admin panel", async ({ page }) => {
  await page.goto("/chat");
  await openAccountMenu(page);
  await expect(page.getByRole("menuitem", { name: "Admin panel" })).toBeVisible();

  await asOrdinaryAccount(page);
  await page.reload();
  await openAccountMenu(page);
  await expect(page.getByRole("menuitem", { name: "Admin panel" })).toHaveCount(0);
});

test("an ordinary account cannot reach administrator settings by address", async ({ page }) => {
  await asOrdinaryAccount(page);
  await page.goto("/settings/attachments");
  await expect(page.getByRole("heading", { name: "This settings page is unavailable." })).toBeVisible();
  await page.goto("/admin/llm");
  await expect(page).toHaveURL(url => url.pathname === "/chat");
});

test("a setting that could not be saved says so and shows the saved value again", async ({ page }) => {
  await page.route("**/api/settings/chat-response-timeout*", route =>
    route.fulfill({ status: 500, json: { detail: "Save failed" } }),
  );
  await page.goto("/settings/general");
  const timeout = page.getByRole("spinbutton", { name: "Timeout (seconds)" });
  await expect(timeout).toHaveValue("180");
  await timeout.fill("240");
  await timeout.blur();
  await expect(page.getByRole("alert").filter({ hasText: "Failed to save." })).toBeVisible();
  await expect(timeout).toHaveValue("180");
});

test("a model change that could not be saved says so and shows the saved name again", async ({ page }) => {
  await page.route("**/api/settings/apply/registry*", route =>
    route.fulfill({ status: 500, json: { detail: "Save failed" } }),
  );
  await page.goto("/admin/llm");
  await page.getByRole("button", { name: "Scripted model", exact: true }).first().click();
  const displayName = page.getByRole("textbox", { name: "Display name" });
  await displayName.fill("Renamed model");
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Save failed" })).toBeVisible();
  await expect(displayName).toHaveValue("Scripted model");
});
