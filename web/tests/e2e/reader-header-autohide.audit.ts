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

async function mockApi(page: Page, layout: "scroll" | "paged") {
  await page.addInitScript(
    ([book, mode]) => {
      try {
        window.localStorage.setItem(`gradus.reader.layout.anonymous.${book}`, mode);
      } catch {
        /* storage unavailable */
      }
    },
    [BOOK, layout] as const,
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

const header = (page: Page) => page.locator("[data-reader-header]");
const scroller = (page: Page) => page.locator("[data-reader-scroll]");

async function hiddenState(page: Page) {
  return header(page).evaluate((element) => ({
    hidden: element.getAttribute("data-hidden"),
    transform: getComputedStyle(element).transform,
    opacity: getComputedStyle(element).opacity,
  }));
}

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

async function waitForReader(page: Page) {
  await expect(scroller(page)).toBeVisible();
  await expect(page.locator("[data-reader-scroll] p").first()).toBeVisible();
}

async function wheelDown(page: Page) {
  const box = await scroller(page).boundingBox();
  if (!box) throw new Error("reader scroller has no box");
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  for (let i = 0; i < 4; i += 1) {
    await page.mouse.wheel(0, 120);
    await page.waitForTimeout(60);
  }
}

async function wheelUp(page: Page) {
  const box = await scroller(page).boundingBox();
  if (!box) throw new Error("reader scroller has no box");
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.wheel(0, -120);
  await page.waitForTimeout(60);
}

async function assertScrollHides(page: Page, tag: string) {
  await waitForReader(page);
  const scrollable = await scroller(page).evaluate(
    (element) => element.scrollHeight - element.clientHeight,
  );
  expect(scrollable, "the reader column must be scrollable").toBeGreaterThan(200);
  // A panel opened on a cited page restores its scroll position, which can
  // already tuck the header away; an upward wheel brings it back.
  await wheelUp(page);
  await expect(header(page)).toHaveAttribute("data-hidden", "false");
  await shot(page, `${tag}-before`);
  await wheelDown(page);
  await expect(header(page)).toHaveAttribute("data-hidden", "true");
  await expect
    .poll(async () => (await hiddenState(page)).opacity)
    .toBe("0");
  await shot(page, `${tag}-scrolled`);
  await wheelUp(page);
  await expect(header(page)).toHaveAttribute("data-hidden", "false");
  await expect.poll(async () => (await hiddenState(page)).opacity).toBe("1");
}

test.describe("reader header auto-hide in real Chromium", () => {
  test("desktop full route: header is flush, in flow, and never hides", async ({
    page,
  }) => {
    await mockApi(page, "scroll");
    await page.goto(`${BASE_URL}/learning/reader/${BOOK}?source=synth`, {
      waitUntil: "domcontentloaded",
    });
    await waitForReader(page);
    await header(page).locator('[data-reader-action="toc"]').click();
    await expect(
      page.locator("[data-reader-toc] ol button").first(),
    ).toBeVisible();
    await shot(page, "route-desktop-before");

    const geometry = async () =>
      page.evaluate(() => {
        const main = document.getElementById("dt-main")!.getBoundingClientRect();
        const head = document
          .querySelector("[data-reader-header]")!
          .getBoundingClientRect();
        const toc = document
          .querySelector("[data-reader-toc] ol button")
          ?.getBoundingClientRect();
        const title = document
          .querySelector("[data-reader-scroll] h1, [data-reader-scroll] h2")
          ?.getBoundingClientRect();
        const scroll = document
          .querySelector("[data-reader-scroll]")!
          .getBoundingClientRect();
        return {
          mainTop: main.top,
          headTop: head.top,
          headBottom: head.bottom,
          tocTop: toc?.top ?? null,
          titleTop: title?.top ?? null,
          scrollTop: scroll.top,
        };
      });

    const before = await geometry();
    expect(before.headTop, "no gap above the header").toBeLessThanOrEqual(
      before.mainTop + 1,
    );
    expect(before.tocTop, "TOC is open on desktop").not.toBeNull();
    expect(before.tocTop!).toBeGreaterThanOrEqual(before.headBottom);
    expect(before.titleTop!).toBeGreaterThanOrEqual(before.headBottom);
    // In flow: the scrolling column starts below the header, not under it.
    expect(before.scrollTop).toBeGreaterThanOrEqual(before.headBottom - 1);

    await wheelDown(page);
    await page.waitForTimeout(400);
    await expect(header(page)).toHaveAttribute("data-hidden", "false");
    const after = await geometry();
    expect(after.headTop).toBeLessThanOrEqual(after.mainTop + 1);
    expect(after.headBottom).toBeGreaterThan(after.headTop + 20);
    await shot(page, "route-desktop-scrolled");
    await wheelUp(page);
    await expect(header(page)).toHaveAttribute("data-hidden", "false");
  });

  test("side panel, continuous scroll", async ({ page }) => {
    await mockApi(page, "scroll");
    await page.goto(
      `${BASE_URL}/chat?readerBook=${BOOK}&readerPage=synth-p-1&readerSource=synth`,
      { waitUntil: "domcontentloaded" },
    );
    await assertScrollHides(page, "panel-scroll");
  });

  test.describe("mobile viewport", () => {
    test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
    test("full route, paged layout: centre tap toggles at 390px", async ({
      page,
    }) => {
      await mockApi(page, "paged");
      await page.goto(`${BASE_URL}/learning/reader/${BOOK}?source=synth`, {
        waitUntil: "domcontentloaded",
      });
      await waitForReader(page);
      const box = await scroller(page).boundingBox();
      if (!box) throw new Error("reader scroller has no box");
      await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
      await expect(header(page)).toHaveAttribute("data-hidden", "true");
      await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
      await expect(header(page)).toHaveAttribute("data-hidden", "false");
    });

    test("full route, continuous scroll at 390px", async ({ page }) => {
      await mockApi(page, "scroll");
      await page.goto(`${BASE_URL}/learning/reader/${BOOK}?source=synth`, {
        waitUntil: "domcontentloaded",
      });
      await assertScrollHides(page, "mobile-scroll");
    });
  });
});
