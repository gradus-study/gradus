// Modified by the Gradus project, 2026.
import { sourceModuleInventory } from "./fixtures/modules";
import { test, expect } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route(url => url.pathname === "/api/modules", route => route.fulfill({ json: sourceModuleInventory }));
  await page.goto("/");
  // The page itself: the frame drawn while it loads has no links or images to check.
  await expect(page.getByRole("main").getByRole("heading", { level: 1 })).toBeVisible();
});

// Minimal compliance and UX checks without external deps (axe-core)
// Focus on semantic landmarks, headings, alt text and link names.

test.describe("Compliance :: Accessibility & Semantics", () => {
  test("home page exposes main landmark and H1", async ({ page }) => {
    await expect(page.getByRole("main")).toHaveCount(1);
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  });

  test("images provide alt text", async ({ page }) => {
    // An empty alt is right for a picture that says nothing the text beside it does not.
    await expect(page.locator('img:not([alt]):not([aria-hidden="true"])')).toHaveCount(0);
  });

  test("links have accessible names", async ({ page }) => {
    const links = await page.getByRole("link").all();
    expect(links.length).toBeGreaterThan(0);
    for (const link of links) await expect(link).toHaveAccessibleName(/\S/);
  });

  test("viewport meta present for responsive UX", async ({ page }) => {
    const hasViewport = await page.$('meta[name="viewport"]');
    expect(!!hasViewport, "Missing viewport meta tag").toBe(true);
  });
});
