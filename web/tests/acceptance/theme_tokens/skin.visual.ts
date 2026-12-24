// Runtime behaviour of the data-skin axis. Rules: attribute data-skin on <html>; localStorage key
// deeptutor-skin, independent of deeptutor-theme; default "clarity"; unknown
// values fall back to "clarity". Under deeptutor the upstream palette classes are
// unchanged; under clarity light (no class) or .dark comes from its own key
// deeptutor-clarity-appearance.
import { expect, installStubs, test } from "./support";
import type { Page } from "@playwright/test";

async function loadWith(page: Page, storage: Record<string, string>): Promise<void> {
  await installStubs(page);
  await page.addInitScript((entries) => {
    try {
      window.localStorage.clear();
      for (const [key, value] of Object.entries(entries)) {
        window.localStorage.setItem(key, value);
      }
    } catch {
      /* storage disabled */
    }
  }, storage);
  await page.goto("/login", { waitUntil: "load" });
  await page.waitForFunction(() => document.documentElement.hasAttribute("data-ui-layout"));
}

test("data-skin defaults to clarity when nothing is stored", async ({ page }) => {
  await loadWith(page, {});
  await expect(page.locator("html")).toHaveAttribute("data-skin", "clarity");
});

test("an unknown deeptutor-skin value falls back to clarity", async ({ page }) => {
  await loadWith(page, { "deeptutor-skin": "no-such-skin" });
  await expect(page.locator("html")).toHaveAttribute("data-skin", "clarity");
});

test("clarity ignores the account palette and uses its own key", async ({ page }) => {
  await loadWith(page, { "deeptutor-theme": "glass", "deeptutor-clarity-appearance": "dark" });
  await expect(page.locator("html")).toHaveAttribute("data-skin", "clarity");
  await expect(page.locator("html")).toHaveClass(/^dark$/);
});

test("an explicit deeptutor-skin=deeptutor is accepted", async ({ page }) => {
  await loadWith(page, { "deeptutor-skin": "deeptutor" });
  await expect(page.locator("html")).toHaveAttribute("data-skin", "deeptutor");
});

test("data-skin is orthogonal to the dark class (deeptutor-theme=dark)", async ({ page }) => {
  await loadWith(page, { "deeptutor-theme": "dark", "deeptutor-skin": "deeptutor" });
  await expect(page.locator("html")).toHaveClass(/\bdark\b/);
  await expect(page.locator("html")).toHaveAttribute("data-skin", "deeptutor");
});

test("data-skin is orthogonal to glass (deeptutor-theme=glass)", async ({ page }) => {
  await loadWith(page, { "deeptutor-theme": "glass", "deeptutor-skin": "deeptutor" });
  await expect(page.locator("html")).toHaveClass(/\btheme-glass\b/);
  await expect(page.locator("html")).toHaveAttribute("data-skin", "deeptutor");
});

test("deeptutor-theme=snow still paints .theme-snow and data-skin stays deeptutor", async ({ page }) => {
  await loadWith(page, { "deeptutor-theme": "snow", "deeptutor-skin": "deeptutor" });
  await expect(page.locator("html")).toHaveClass(/\btheme-snow\b/);
  await expect(page.locator("html")).toHaveAttribute("data-skin", "deeptutor");
});

test("a bogus deeptutor-theme value does not change data-skin", async ({ page }) => {
  await loadWith(page, { "deeptutor-theme": "bogus", "deeptutor-skin": "bogus" });
  await expect(page.locator("html")).toHaveAttribute("data-skin", "clarity");
});
