// Helpers for the theme visual specs (screens.visual.ts, skin.visual.ts).
// Baselines are captured locally and never committed (see .gitignore).

import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import type { Page } from "@playwright/test";
import { UI_LAYOUT_STORAGE_KEY } from "../../../lib/ui-layout";

export { test, expect } from "@playwright/test";

/** Gate directory (this file's folder). Baselines and run output live below it. */
export const GATE_DIR = __dirname;
export const BASELINE_DIR = path.join(GATE_DIR, "__baseline__");
/** Run output (test-results) lives under the gate folder, gitignored. */
export const WORK_DIR = path.join(GATE_DIR, ".work");
/**
 * TMPDIR for the runner, the dev server and Chromium profiles. On disk, not /tmp.
 * It is kept short on purpose: Chromium's singleton socket path must stay under
 * 108 bytes, which a TMPDIR inside the worktree exceeds.
 */
export const TMP_DIR = process.env.THEME_VISUAL_TMP ?? path.join(os.homedir(), ".cache", "theme-visual", "tmp");
// Turbopack panics when TMPDIR is missing, so create it before any server starts.
fs.mkdirSync(TMP_DIR, { recursive: true });

/** Artificial latency (ms) for every stubbed API response; 0 in normal runs. */
const STUB_DELAY_MS = Number(process.env.THEME_VISUAL_STUB_DELAY_MS ?? 0);

/** Local port for `next dev`. Override with THEME_VISUAL_PORT if busy. */
export const GATE_PORT = Number(process.env.THEME_VISUAL_PORT ?? 3917);
export const GATE_ORIGIN = `http://127.0.0.1:${GATE_PORT}`;

/**
 * Chromium already present under ~/.cache/ms-playwright (never installed by the specs).
 * This default and the TMP_DIR default above fit this Linux dev machine only; override
 * them with THEME_VISUAL_CHROME and THEME_VISUAL_TMP.
 */
export const CHROME_PATH =
  process.env.THEME_VISUAL_CHROME ??
  path.join(os.homedir(), ".cache", "ms-playwright", "chromium-1248", "chrome-linux64", "chrome");

/**
 * On this machine the cached Chromium needs shared libraries (nss, nspr, glib,
 * ...) that are absent from the system loader path. THEME_VISUAL_LD_LIBRARY_PATH
 * supplies their 64-bit directories. Only the browser's
 * environment is changed, never the system. Unset = no change.
 */
export const CHROME_ENV: Record<string, string> = {
  ...(Object.fromEntries(
    Object.entries(process.env).filter((e): e is [string, string] => typeof e[1] === "string"),
  ) as Record<string, string>),
  ...(process.env.THEME_VISUAL_LD_LIBRARY_PATH
    ? {
        LD_LIBRARY_PATH: [process.env.THEME_VISUAL_LD_LIBRARY_PATH, process.env.LD_LIBRARY_PATH ?? ""]
          .filter(Boolean)
          .join(":"),
      }
    : {}),
};

/** Fixed clock: Date.now() is frozen here in every page. */
export const FIXED_TIME = new Date("2026-11-14T10:00:00+08:00");

/**
 * Palette cells. Key = name in snapshot file names; `stored` = localStorage
 * `deeptutor-theme`, `skin` = localStorage `deeptutor-skin` (lib/theme.ts
 * paletteClasses maps the pair onto <html> classes).
 *   cream -> :root          (deeptutor, stored "light")
 *   dark  -> .dark          (deeptutor, stored "dark")
 *   snow  -> .theme-snow    (deeptutor, UI name "Default", stored "snow")
 *   glass -> .theme-glass   (deeptutor, stored "glass", also carries .dark)
 *   clarity-light / clarity-dark -> [data-skin="clarity"] without / with .dark,
 *     from `deeptutor-clarity-appearance` (`clarity`), not the account theme
 *   radix-light / radix-dark -> [data-skin="radix"] without / with .dark,
 *     from `deeptutor-radix-appearance`, independent of the other skins
 * "System" is not a cell.
 */
export const PALETTES: Array<{
  name: string;
  stored: string;
  skin: string;
  clarity?: string;
  radix?: string;
}> = [
  { name: "cream", stored: "light", skin: "deeptutor" },
  { name: "dark", stored: "dark", skin: "deeptutor" },
  { name: "snow", stored: "snow", skin: "deeptutor" },
  { name: "glass", stored: "glass", skin: "deeptutor" },
  { name: "clarity-light", stored: "snow", skin: "clarity", clarity: "light" },
  { name: "clarity-dark", stored: "snow", skin: "clarity", clarity: "dark" },
  { name: "radix-light", stored: "snow", skin: "radix", radix: "light" },
  { name: "radix-dark", stored: "snow", skin: "radix", radix: "dark" },
];

/** Layout cells: localStorage UI_LAYOUT_STORAGE_KEY, lib/ui-layout.ts. `tm` (Gradus) is the default. */
export const LAYOUTS = ["tm", "classic", "modern"] as const;

export const VIEWPORTS: Array<{ name: string; width: number; height: number }> = [
  { name: "1400", width: 1400, height: 900 },
  { name: "390", width: 390, height: 844 },
];

/** Screenshot routes. */
export const PUBLIC_ROUTES = ["/chat", "/learning", "/knowledge-bases", "/settings", "/login"];

export function routeSlug(route: string): string {
  return route === "/" ? "root" : route.replace(/^\//, "").replace(/\//g, "-");
}

export function snapshotName(route: string, palette: string, layout: string, viewport: string): string {
  return `${routeSlug(route)}--${palette}--${layout}--${viewport}`;
}

/**
 * Deterministic empty payload. It carries the keys the workspace pages read
 * (e.g. learning-index `sources` and `failed`) so pages render their normal
 * empty states instead of the error boundary. No book text, no real data.
 */
export const FIXTURE_BODY = JSON.stringify({
  // One empty array per learning kind: learningTodos and learningSurfaceStats
  // read these directly, and a missing array races the error boundary.
  sources: { mastery: [], practice: [] },
  failed: [],
  items: [],
  data: [],
  total: 0,
  sessions: [],
  notebooks: [],
  knowledge_bases: [],
  conversations: [],
  modules: [],
});

/**
 * Stub every backend call. The gate never reaches a real backend: API traffic
 * (same-origin /api/* or the backend port) gets a deterministic empty payload,
 * WebSocket traffic to the backend is closed at once, and any other external
 * host is aborted so nothing leaves localhost.
 */
export async function installStubs(page: Page): Promise<void> {
  await page.route(/\/api\/|:8001\//, async (route) => {
    const request = route.request();
    // Stress knob: delay every stubbed response to expose render/fetch races.
    if (STUB_DELAY_MS > 0) await new Promise((resolve) => setTimeout(resolve, STUB_DELAY_MS));
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204 });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: FIXTURE_BODY,
    });
  });
  // Page customization: a 404 keeps the built-in DEFAULT_PAGE_CUSTOMIZATION
  // (PageCustomizationContext keeps its default on error). Registered after the
  // generic route so it takes precedence.
  await page.route(/\/api\/settings\/page-customization/, (route) =>
    route.fulfill({ status: 404, contentType: "application/json", body: "{}" }),
  );
  await page.routeWebSocket(/\/ws\/|:8001/, (ws) => ws.close({ code: 1000 }));
  await page.route(/^https?:\/\/(?!127\.0\.0\.1|localhost)/, (route) => route.abort());
}

/**
 * Pin theme and layout before any page script runs, freeze the clock, and
 * stub the backend. Call before page.goto().
 */
export async function preparePage(
  page: Page,
  // Callers without a skin keep the upstream palettes their baselines show.
  palette: { stored: string; skin?: string; clarity?: string; radix?: string },
  layout: string,
): Promise<void> {
  await page.clock.setFixedTime(FIXED_TIME);
  await page.addInitScript(
    ({ stored, skin, clarity, radix, layout, layoutKey }) => {
      try {
        window.localStorage.setItem("deeptutor-theme", stored);
        window.localStorage.setItem("deeptutor-skin", skin);
        if (clarity) window.localStorage.setItem("deeptutor-clarity-appearance", clarity);
        if (radix) window.localStorage.setItem("deeptutor-radix-appearance", radix);
        window.localStorage.setItem(layoutKey, layout);
      } catch {
        /* storage disabled: the gate then fails visibly rather than silently */
      }
    },
    {
      stored: palette.stored,
      skin: palette.skin ?? "deeptutor",
      clarity: palette.clarity,
      radix: palette.radix,
      layout,
      layoutKey: UI_LAYOUT_STORAGE_KEY,
    },
  );
  trackRequests(page);
  await installStubs(page);
  page.on("pageerror", (error) => {
    console.log(`PAGEERROR ${error.stack ?? error.message}`);
  });
}

/** Requests still in flight per page (HTTP only; WebSockets are stubbed and closed). */
const inFlight = new WeakMap<Page, { count: number }>();

function trackRequests(page: Page): void {
  const state = { count: 0 };
  inFlight.set(page, state);
  page.on("request", () => {
    state.count += 1;
  });
  const done = () => {
    state.count = Math.max(0, state.count - 1);
  };
  page.on("requestfinished", done);
  page.on("requestfailed", done);
}

/** Resolve once `predicate` has held continuously for `quietMs` (polling every 50 ms). */
async function holdsFor(
  predicate: () => boolean | Promise<boolean>,
  quietMs: number,
  timeoutMs: number,
): Promise<void> {
  const start = Date.now();
  let since = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (await predicate()) {
      if (Date.now() - since >= quietMs) return;
    } else {
      since = Date.now();
    }
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw new Error(`page did not settle within ${timeoutMs} ms`);
}

/**
 * Wait until the page is quiescent, then freeze motion and hide dev chrome.
 *
 * Root cause of the /learning flake: client state is fetched after hydration
 * (CapabilityAccessProvider probes /api/settings and renders the page
 * optimistically until the probe returns, then swaps in the "Feature locked"
 * notice; the learning index loads behind a "Loading..." state). A fixed sleep
 * or a best-effort networkidle races those swaps, so the screenshot captured
 * either state depending on machine load. Settling therefore waits for (1) no
 * HTTP request in flight and (2) no DOM mutation for a quiet window, and only
 * then (3) fonts ready and a second quiet check after clearing focus/hover.
 */
export async function settle(page: Page): Promise<void> {
  await page.waitForLoadState("load");
  const state = inFlight.get(page);
  const quiet = async () => {
    await holdsFor(() => (state ? state.count === 0 : true), 300, 20_000);
    await page.evaluate(
      (quietMs) =>
        new Promise<void>((resolve) => {
          let timer = 0;
          const finish = () => {
            observer.disconnect();
            window.clearTimeout(timer);
            window.clearTimeout(cap);
            resolve();
          };
          const arm = () => {
            window.clearTimeout(timer);
            timer = window.setTimeout(finish, quietMs);
          };
          const observer = new MutationObserver(arm);
          observer.observe(document.documentElement, {
            subtree: true,
            childList: true,
            attributes: true,
            characterData: true,
          });
          const cap = window.setTimeout(finish, 10_000);
          arm();
        }),
      500,
    );
  };
  await quiet();
  await page.addStyleTag({
    content: `
      *, *::before, *::after {
        transition: none !important;
        animation: none !important;
        caret-color: transparent !important;
      }
      nextjs-portal, [data-nextjs-dev-tools-button], [data-next-badge-root] {
        display: none !important;
      }
    `,
  });
  await page.evaluate(() => document.fonts.ready.then(() => true));
  // Focus rings and hover states depend on timing (autofocus, the last pointer
  // position), so clear both before capture.
  await page.evaluate(() => {
    const active = document.activeElement as HTMLElement | null;
    active?.blur();
  });
  await page.mouse.move(0, 0);
  await quiet();
  // Blurred box-shadows rasterise by +-1 level depending on the repaint history
  // (a partial repaint after the loading swaps vs a first full paint). Drop the
  // layout and force one full repaint so every run paints from scratch.
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        const root = document.documentElement;
        root.style.display = "none";
        void root.offsetHeight;
        root.style.display = "";
        requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
      }),
  );
}
