// MIT-licensed project file (not derived from DeepTutor sources).
import { expect, test, type Page } from "@playwright/test";

import { emptyLearningIndex } from "./fixtures/learning-index";
import { sourceModuleInventory } from "./fixtures/modules";

const BASE_URL = process.env.WEB_BASE_URL || "http://localhost:3000";
const BOOK = "synth-lighthouse-notes";
const SHOTS = process.env.READER_SHOTS_DIR || "";

function json(data: unknown) {
  return {
    status: 200,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(data),
  };
}

interface ReaderPreferences {
  layout: "scroll" | "paged";
  mode: "reflow" | "original";
}

async function mockApi(page: Page, preferences: ReaderPreferences) {
  await page.addInitScript(
    ([book, layout, mode]) => {
      try {
        window.localStorage.setItem(`gradus.reader.layout.anonymous.${book}`, layout);
        window.localStorage.setItem(`gradus.reader.mode.anonymous.${book}`, mode);
      } catch {
        /* storage unavailable */
      }
    },
    [BOOK, preferences.layout, preferences.mode] as const,
  );
  await page.route("**/api/**", async (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/api/modules") return route.fulfill({ json: sourceModuleInventory });
    if (pathname === "/api/dashboard/learning-index") {
      return route.fulfill(json(emptyLearningIndex));
    }
    // A catalog in the settings payload marks an admin, which is never gated.
    if (pathname === "/api/settings") return route.fulfill(json({ catalog: [] }));
    if (pathname === "/api/auth/status") {
      return route.fulfill(
        json({ enabled: false, authenticated: true, is_admin: true }),
      );
    }
    if (pathname === "/api/settings/page-customization") {
      return route.fulfill(
        json({
          chat: {
            hidden_modes: [],
            controls: { skills: true, mcp: true, preferences: true, voice: true },
          },
          learning: { hidden_features: [] },
        }),
      );
    }
    if (pathname === "/api/settings/ui") {
      return route.fulfill(
        json({ ui: { theme: "light", language: "en", response_language: "en" } }),
      );
    }
    if (pathname === "/api/sessions") return route.fulfill(json({ sessions: [] }));
    if (pathname === "/api/settings/llm-options") {
      return route.fulfill(json({ options: [], active: null }));
    }
    if (pathname === "/api/system/status") {
      return route.fulfill(json({ backend: { status: "online" } }));
    }
    if (pathname === "/api/task-board") {
      return route.fulfill(
        json({ cards: [], session_links: [], colors: {}, revision: 0 }),
      );
    }
    if (pathname.includes("workspaces")) {
      return route.fulfill(json({ workspaces: [], active_workspace_id: "" }));
    }
    if (pathname.includes("capabilities")) return route.fulfill(json({ capabilities: [] }));
    if (pathname.includes("tools")) return route.fulfill(json({ tools: [] }));
    if (pathname.includes("knowledge")) return route.fulfill(json({ knowledge_bases: [] }));
    if (pathname.includes("folders")) return route.fulfill(json({ folders: [] }));
    if (pathname.includes("tags")) return route.fulfill(json({ tags: [] }));
    if (pathname.includes("activities")) return route.fulfill(json({ activities: [] }));
    return route.fulfill(json({}));
  });
}

const scroller = (page: Page) => page.locator("[data-reader-scroll]");
const pageInput = (page: Page) => page.locator("[data-reader-page-input]");
const pageTotal = (page: Page) => page.locator("[data-reader-page-total]");
const zoomValue = (page: Page) => page.locator("[data-reader-zoom-value]");
const fontSizeValue = (page: Page) => page.locator("[data-reader-font-size]");

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

async function openReader(page: Page, preferences: ReaderPreferences) {
  await mockApi(page, preferences);
  await page.goto(`${BASE_URL}/learning/reader/${BOOK}?source=synth`, {
    waitUntil: "domcontentloaded",
  });
  await expect(scroller(page)).toBeVisible();
  await expect(
    page
      .locator(
        preferences.mode === "original"
          ? "[data-reader-page-id] img"
          : "[data-reader-page-id] [data-reader-reflow]",
      )
      .first(),
  ).toBeVisible();
  await expect(pageInput(page)).toHaveValue("1");
  await expect(pageTotal(page)).toHaveText("/ 5");
}

/**
 * Both ends of the horizontal scroll, measured against the scrollport.
 *
 * Setting `scrollLeft` and reading the rects in the same task forces layout,
 * so the numbers describe the position the learner actually sees.
 */
async function horizontalGeometry(page: Page) {
  return page.evaluate(() => {
    const scroll = document.querySelector<HTMLElement>("[data-reader-scroll]")!;
    const image = document.querySelector<HTMLElement>("[data-reader-page-id] img")!;
    const column = document.querySelector<HTMLElement>("[data-reader-column]")!;

    scroll.scrollLeft = 0;
    const scrollRect = scroll.getBoundingClientRect();
    const startRect = image.getBoundingClientRect();
    const start = {
      scrollLeft: scroll.scrollLeft,
      gutterLeft: startRect.left - scrollRect.left,
      pageLeft: startRect.left,
    };

    const max = scroll.scrollWidth - scroll.clientWidth;
    scroll.scrollLeft = max;
    const endRect = image.getBoundingClientRect();
    const end = {
      scrollLeft: scroll.scrollLeft,
      max,
      gutterRight: scrollRect.right - endRect.right,
    };

    return {
      start,
      end,
      clientWidth: scroll.clientWidth,
      scrollWidth: scroll.scrollWidth,
      pageWidth: startRect.width,
      columnWidth: column.getBoundingClientRect().width,
      columnMaxWidth: getComputedStyle(column).maxWidth,
      zoom: document.querySelector("[data-reader-zoom-value]")?.textContent ?? "",
    };
  });
}

async function zoomTo150(page: Page) {
  const zoomIn = page.getByRole("button", { name: "Zoom in" });
  await zoomIn.click();
  await zoomIn.click();
  await expect(zoomValue(page)).toHaveText("150%");
}

test.describe("reader zoom geometry in real Chromium", () => {
  test("desktop full route, original page at 150%: the page starts at the scroll origin and both ends are flush", async ({
    page,
  }) => {
    await openReader(page, { layout: "scroll", mode: "original" });
    await zoomTo150(page);
    await shot(page, "zoom-scroll-150");

    const geometry = await horizontalGeometry(page);
    // The overflowing box is the column, so the fit cap is gone and the column
    // is exactly 1.5x the reading width it had at fit.
    const fitWidth = Math.min(geometry.clientWidth, 768);
    expect(geometry.columnMaxWidth).toBe("none");
    expect(Math.abs(geometry.columnWidth - fitWidth * 1.5)).toBeLessThanOrEqual(2);
    // Scrolling starts at the page's own left edge — no centred gutter.
    expect(geometry.start.scrollLeft).toBe(0);
    expect(Math.abs(geometry.start.gutterLeft)).toBeLessThanOrEqual(2);
    // Nothing is clipped: the scroll range covers the whole page, and its far
    // end stops exactly at the page's right edge, mirroring the start.
    expect(geometry.end.max).toBeGreaterThan(0);
    expect(Math.abs(geometry.scrollWidth - geometry.pageWidth)).toBeLessThanOrEqual(2);
    expect(Math.abs(geometry.end.gutterRight)).toBeLessThanOrEqual(2);
  });

  test("desktop full route, paged layout at 150%: the same geometry", async ({
    page,
  }) => {
    await openReader(page, { layout: "paged", mode: "original" });
    await zoomTo150(page);
    await shot(page, "zoom-paged-150");

    const geometry = await horizontalGeometry(page);
    const fitWidth = Math.min(geometry.clientWidth, 768);
    expect(Math.abs(geometry.columnWidth - fitWidth * 1.5)).toBeLessThanOrEqual(2);
    expect(geometry.start.scrollLeft).toBe(0);
    expect(Math.abs(geometry.start.gutterLeft)).toBeLessThanOrEqual(2);
    expect(Math.abs(geometry.scrollWidth - geometry.pageWidth)).toBeLessThanOrEqual(2);
    expect(Math.abs(geometry.end.gutterRight)).toBeLessThanOrEqual(2);
  });

  test("ctrl+wheel steps the reader zoom and never turns the page", async ({
    page,
  }) => {
    await openReader(page, { layout: "scroll", mode: "original" });
    const box = await scroller(page).boundingBox();
    if (!box) throw new Error("reader scroller has no box");
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);

    // Scroll into the book so a page turn would be visible.
    await page.mouse.wheel(0, 600);
    await page.waitForTimeout(300);
    const labelBefore = await pageInput(page).inputValue();
    const widthBefore = await page.evaluate(() => window.innerWidth);

    // Trackpad pinches arrive as ctrl+wheel in Chromium; Control on the
    // keyboard sends exactly the same event.
    await page.keyboard.down("Control");
    await page.mouse.wheel(0, -120);
    await page.keyboard.up("Control");
    await expect(zoomValue(page)).toHaveText("125%");
    await page.waitForTimeout(400);

    // The gesture zoomed the reader, not the app, and it did not page.
    expect(await page.evaluate(() => window.innerWidth)).toBe(widthBefore);
    expect(await pageInput(page).inputValue()).toBe(labelBefore);

    await page.keyboard.down("Control");
    await page.mouse.wheel(0, 120);
    await page.keyboard.up("Control");
    await expect(zoomValue(page)).toHaveText("100%");
    expect(await pageInput(page).inputValue()).toBe(labelBefore);
  });

  test("ctrl+wheel in reflow mode steps the text size without turning the page", async ({
    page,
  }) => {
    await openReader(page, { layout: "scroll", mode: "reflow" });
    const box = await scroller(page).boundingBox();
    if (!box) throw new Error("reader scroller has no box");
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);

    await page.mouse.wheel(0, 600);
    await page.waitForTimeout(300);
    const labelBefore = await pageInput(page).inputValue();

    await page.keyboard.down("Control");
    await page.mouse.wheel(0, -120);
    await page.keyboard.up("Control");
    await expect(fontSizeValue(page)).toHaveText("115%");
    await page.waitForTimeout(400);
    expect(await pageInput(page).inputValue()).toBe(labelBefore);
  });

  test("a plain wheel still scrolls the column and changes nothing else", async ({
    page,
  }) => {
    await openReader(page, { layout: "scroll", mode: "original" });
    const box = await scroller(page).boundingBox();
    if (!box) throw new Error("reader scroller has no box");
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    const scrollTopBefore = await scroller(page).evaluate((element) => element.scrollTop);

    // One notch stays inside page 1, so the page the column reports cannot
    // change: the wheel is scrolling, not turning.
    await page.mouse.wheel(0, 120);
    await expect
      .poll(async () => scroller(page).evaluate((element) => element.scrollTop))
      .toBeGreaterThan(scrollTopBefore);
    await expect(zoomValue(page)).toHaveText("100%");
    await expect(pageInput(page)).toHaveValue("1");
    await expect(pageTotal(page)).toHaveText("/ 5");
  });
});
