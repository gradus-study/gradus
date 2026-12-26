// Modified by the Gradus project, 2026.
import { sourceModuleInventory } from "./fixtures/modules";
import { expect, test } from "@playwright/test";

const BASE_URL = process.env.WEB_BASE_URL || "http://127.0.0.1:3300";

const surfaces = [
  ["Chat", "/chat"],
  ["Mastery", "/learning/mastery"],
  ["Settings", "/settings"],
  ["Knowledge", "/knowledge-bases"],
  ["Notebook", "/co-writer"],
] as const;

// Upstream palettes under the deeptutor skin, plus Clarity light and dark
// (its own browser-local key; the account theme does not drive it).
const themes = [
  "snow",
  "light",
  "dark",
  "glass",
  "clarity-light",
  "clarity-dark",
] as const;
const languages = ["en", "zh"] as const;
const viewports = [
  ["mobile", { width: 390, height: 844 }],
  // A 1440 px desktop at 200% browser zoom exposes roughly 720 CSS pixels.
  ["desktop-200pct", { width: 720, height: 500 }],
  ["tablet", { width: 820, height: 1180 }],
  ["desktop", { width: 1440, height: 1000 }],
] as const;

for (const theme of themes) {
  for (const language of languages) {
    for (const [viewportName, viewport] of viewports) {
      test(`${theme}/${language}/${viewportName} keeps all primary surfaces usable`, async ({
        browser,
      }) => {
        const context = await browser.newContext({
          viewport,
          reducedMotion: "reduce",
        });
        await context.addInitScript(
          ({ selectedTheme, selectedLanguage }) => {
            if (selectedTheme.startsWith("clarity-")) {
              localStorage.setItem("deeptutor-skin", "clarity");
              localStorage.setItem(
                "deeptutor-clarity-appearance",
                selectedTheme.slice("clarity-".length),
              );
            } else {
              localStorage.setItem("deeptutor-theme", selectedTheme);
              localStorage.setItem("deeptutor-skin", "deeptutor");
            }
            localStorage.setItem("deeptutor-language", selectedLanguage);
          },
          { selectedTheme: theme, selectedLanguage: language },
        );
        await context.route(url => url.pathname === "/api/modules", route => route.fulfill({ json: sourceModuleInventory }));
        const page = await context.newPage();

        for (const [surface, path] of surfaces) {
          await test.step(surface, async () => {
            await page.goto(`${BASE_URL}${path}`, {
              waitUntil: "domcontentloaded",
            });
            // The page itself, not the frame drawn while it loads: that one always fits.
            await expect(page.getByRole("main").getByRole("heading").first()).toBeVisible();

            const rootClasses = await page
              .locator("html")
              .getAttribute("class");
            if (theme === "snow") expect(rootClasses).toContain("theme-snow");
            if (theme === "dark") expect(rootClasses).toContain("dark");
            if (theme === "glass") {
              expect(rootClasses).toContain("dark");
              expect(rootClasses).toContain("theme-glass");
            }
            if (theme === "clarity-dark") {
              expect(await page.locator("html").getAttribute("data-skin")).toBe("clarity");
              expect(rootClasses).toMatch(/\bdark\b/);
              expect(rootClasses || "").not.toMatch(/\btheme-snow\b|\btheme-glass\b/);
            }
            if (theme === "clarity-light") {
              expect(await page.locator("html").getAttribute("data-skin")).toBe("clarity");
              expect(rootClasses || "").not.toMatch(
                /\bdark\b|\btheme-snow\b|\btheme-glass\b/,
              );
            }
            if (theme === "light") {
              expect(rootClasses || "").not.toMatch(
                /\bdark\b|\btheme-snow\b|\btheme-glass\b/,
              );
            }

            const layout = await page.evaluate(() => ({
              viewport: window.innerWidth,
              // On a phone the document is clipped, so its width says nothing there.
              documentWidth: Math.max(
                document.documentElement.scrollWidth,
                document.querySelector("main")!.getBoundingClientRect().right,
              ),
              populatedPasswords: Array.from(
                document.querySelectorAll<HTMLInputElement>(
                  'input[type="password"]',
                ),
              ).filter((input) => input.value.length > 0).length,
              text: document.body.innerText,
            }));
            expect(
              layout.documentWidth,
              `${surface} overflows at ${theme}/${language}/${viewportName}`,
            ).toBeLessThanOrEqual(layout.viewport + 1);
            expect(layout.populatedPasswords).toBe(0);
            expect(layout.text).not.toMatch(
              /\bsk-[A-Za-z0-9_-]{20,}\b|\bBearer\s+[A-Za-z0-9._-]{20,}/,
            );

            const focusables = page.locator(
              'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
            );
            if ((await focusables.count()) > 0) {
              await page.keyboard.press("Tab");
              const focusedTag = await page.evaluate(
                () => document.activeElement?.tagName,
              );
              expect(focusedTag).not.toBe("BODY");
            }
          });
        }

        await context.close();
      });
    }
  }
}
