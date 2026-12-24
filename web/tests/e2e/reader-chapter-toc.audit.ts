// MIT-licensed project file (not derived from DeepTutor sources).
import { expect, test, type Page } from "@playwright/test";

import { emptyLearningIndex } from "./fixtures/learning-index";
import { sourceModuleInventory } from "./fixtures/modules";

const BASE_URL = process.env.WEB_BASE_URL || "http://localhost:3000";
const KB = "books";
const DOCUMENT_KEY = "unit/source.pdf";
const BOOK_ID = `kb1.${base64Url(KB)}.${base64Url(DOCUMENT_KEY)}`;
const SHOTS = process.env.READER_SHOTS_DIR || "";

function base64Url(value: string) {
  return Buffer.from(value, "utf8").toString("base64url");
}

function json(data: unknown) {
  return {
    status: 200,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(data),
  };
}

const BOOK_ROW = {
  book_id: "book:unit",
  kb_id: "kb-books",
  kb_name: KB,
  document_key: DOCUMENT_KEY,
  title: "合成教材",
  authors: [{ name: "合成作者" }],
  language: "zh",
  page_count: 20,
};

const CATALOG = {
  kb_name: KB,
  document_key: DOCUMENT_KEY,
  page_count: 20,
  source: "tree_catalog",
  truncated: true,
  sections: [
    { title: "第一章 起点", level: 1, start_page: 1, end_page: 8 },
    { title: "第一节 概念", level: 2, start_page: 1, end_page: 4 },
    { title: "第二节 方法", level: 2, start_page: 5, end_page: 8 },
    { title: "第二章 进阶", level: 1, start_page: 10, end_page: 20 },
    { title: "第三节 应用", level: 2, start_page: 10, end_page: 20 },
  ],
};

const EMPTY_CATALOG = {
  kb_name: KB,
  document_key: DOCUMENT_KEY,
  // The catalog is unread (`source: "none"`), so the reader's page list comes
  // from the book row above, which reports 20 pages.
  page_count: 20,
  source: "none",
  truncated: false,
  sections: [],
};

const PAGE_IMAGE = `<svg xmlns="http://www.w3.org/2000/svg" width="900" height="1200">
  <rect width="900" height="1200" fill="#f4f1ea"/>
  <text x="450" y="600" text-anchor="middle" font-family="sans-serif" font-size="42">合成页</text>
</svg>`;

async function mockApi(
  page: Page,
  catalog: unknown = CATALOG,
  options: { catalogDelayMs?: number } = {},
) {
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
        json({ ui: { theme: "light", language: "zh", response_language: "zh" } }),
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
    if (pathname === "/api/kb-catalog/books") {
      return route.fulfill(json({ total: 1, offset: 0, limit: 200, items: [BOOK_ROW] }));
    }
    if (pathname === `/api/knowledge-bases/${KB}/book-catalog`) {
      if (options.catalogDelayMs) {
        await new Promise((resolve) => setTimeout(resolve, options.catalogDelayMs));
      }
      return route.fulfill(json(catalog));
    }
    if (pathname === `/api/knowledge-bases/${KB}/source-page`) {
      return route.fulfill({
        status: 200,
        headers: { "content-type": "image/svg+xml" },
        body: PAGE_IMAGE,
      });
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

const drawer = (page: Page) => page.locator("[data-reader-toc]");
const header = (page: Page) => page.locator("[data-reader-header]");
const pageInput = (page: Page) => page.locator("[data-reader-page-input]");
const pageTotal = (page: Page) => page.locator("[data-reader-page-total]");

async function openDrawer(page: Page) {
  await header(page).locator('[data-reader-action="toc"]').click();
  await expect(drawer(page)).toBeVisible();
}

async function expectPage(page: Page, current: number, total: number) {
  await expect(pageInput(page)).toHaveValue(String(current));
  await expect(pageTotal(page)).toHaveText(`/ ${total}`);
}

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

async function openReader(page: Page, target: string = BOOK_ID, query = "?page=3") {
  await page.goto(`${BASE_URL}/learning/reader/${target}${query}`, {
    waitUntil: "domcontentloaded",
  });
  await expect(page.locator("[data-reader-scroll]")).toBeVisible();
}

test.describe("reader chapter catalog", () => {
  test("draws chapters and sections, marks the truncation and follows the page", async ({
    page,
  }) => {
    await mockApi(page);
    await openReader(page);
    await openDrawer(page);

    await expect(drawer(page).locator("[data-reader-toc-tree]")).toBeVisible();
    await expect(
      drawer(page).getByRole("button", { name: "第一章 起点", exact: true }),
    ).toBeVisible();
    await expect(
      drawer(page).getByRole("button", { name: "第一节 概念" }),
    ).toBeVisible();
    await expect(
      drawer(page).locator("[data-reader-toc-truncated]"),
    ).toHaveText("目录过长，已截断");
    await expect(page.locator("[data-reader-chapter]")).toHaveCount(0);
    await expect(header(page).getByRole("heading")).toHaveText("合成教材");
    await expect(header(page).getByRole("heading")).toHaveAttribute(
      "title",
      "合成教材",
    );
    await expect(
      drawer(page).getByRole("button", { name: "第一章 起点", exact: true }),
    ).toHaveAttribute("aria-current", "location");
    await expect(
      drawer(page).getByRole("button", { name: "第一节 概念" }),
    ).toHaveAttribute("aria-current", "page");
    // The next chapter keeps its sections folded; only the current chapter
    // opens on its own.
    const chapterTwoSections = drawer(page).getByRole("button", {
      name: "展开 第二章 进阶 的小节",
    });
    await expect(chapterTwoSections).toHaveAttribute("aria-expanded", "false");
    await expect(
      drawer(page).getByRole("button", { name: "第三节 应用" }),
    ).toHaveCount(0);
    await expectPage(page, 3, 20);
    await shot(page, "catalog-desktop");

    // The chevron only unfolds; the chapter title is what moves the reader.
    await chapterTwoSections.click();
    await expectPage(page, 3, 20);
    await expect(
      drawer(page).getByRole("button", { name: "第三节 应用" }),
    ).toBeVisible();
    await drawer(page)
      .getByRole("button", { name: "收起 第二章 进阶 的小节" })
      .click();
    await expect(
      drawer(page).getByRole("button", { name: "第三节 应用" }),
    ).toHaveCount(0);

    await drawer(page).getByRole("button", { name: "第二节 方法" }).click();
    await expectPage(page, 5, 20);
    await expect(
      drawer(page).getByRole("button", { name: "第二节 方法" }),
    ).toHaveAttribute("aria-current", "page");

    await drawer(page)
      .getByRole("button", { name: "第二章 进阶", exact: true })
      .click();
    await expectPage(page, 10, 20);
    await expect(
      drawer(page).getByRole("button", { name: "第二章 进阶", exact: true }),
    ).toHaveAttribute("aria-current", "location");
    await expect(
      drawer(page).getByRole("button", { name: "第三节 应用" }),
    ).toHaveAttribute("aria-current", "page");
    await expect(page.locator("[data-reader-chapter]")).toHaveCount(0);
    // The full-page reader tucks the app rail away without rewriting the
    // learner's saved sidebar preference.
    await expect(page.locator(".tm-rail")).toBeVisible();
    await expect(page.locator(".tm-sidebar")).toHaveCount(0);
    expect(
      await page.evaluate(() =>
        window.localStorage.getItem("deeptutor.sidebarCollapsed"),
      ),
    ).toBeNull();
  });

  test.describe("narrow header", () => {
    test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

    test("keeps the one-row header to the book title", async ({ page }) => {
      await mockApi(page);
      await openReader(page);

      await expectPage(page, 3, 20);
      await expect(page.locator("[data-reader-chapter]")).toHaveCount(0);
      await expect(header(page).getByRole("heading")).toHaveText("合成教材");
      const box = await header(page).boundingBox();
      if (!box) throw new Error("reader header has no box");
      expect(box.height).toBeLessThanOrEqual(56);
    });
  });

  test("shows the empty state when the catalog is empty", async ({ page }) => {
    await mockApi(page, EMPTY_CATALOG);
    await openReader(page, BOOK_ID, "?page=1");
    await openDrawer(page);

    await expect(drawer(page).locator("[data-reader-toc-tree]")).toHaveCount(0);
    await expect(drawer(page).locator("[data-reader-toc-empty]")).toHaveText(
      "这本书没有可用的目录",
    );
    await expect(drawer(page).getByRole("button", { name: "第 1 页" })).toHaveCount(0);
    await expect(drawer(page).locator("[data-reader-toc-truncated]")).toHaveCount(0);
    await expect(page.locator("[data-reader-chapter]")).toHaveCount(0);
    await expectPage(page, 1, 20);
    await shot(page, "catalog-fallback");
  });

  test("keeps the generating state before a slow catalog arrives", async ({ page }) => {
    await mockApi(page, CATALOG, { catalogDelayMs: 4000 });
    await openReader(page, BOOK_ID, "?page=1");
    await openDrawer(page);

    // The reading column has its pages; the drawer never lists page numbers
    // and shows the build state while the tree is on the wire.
    await expectPage(page, 1, 20);
    await expect(drawer(page).locator("[data-reader-toc-generating]")).toHaveText(
      "正在生成目录…",
    );
    await expect(drawer(page).getByRole("button", { name: "第 1 页" })).toHaveCount(0);
    await expect(drawer(page).locator("[data-reader-toc-tree]")).toHaveCount(0);

    // The arrived catalog replaces the generating state in place.
    await expect(drawer(page).locator("[data-reader-toc-tree]")).toBeVisible({
      timeout: 10_000,
    });
    await expect(
      drawer(page).getByRole("button", { name: "第一章 起点", exact: true }),
    ).toBeVisible();
    await expectPage(page, 1, 20);
  });
});
