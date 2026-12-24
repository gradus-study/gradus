// MIT-licensed project file (not derived from DeepTutor sources).
// Captures review screenshots of the question-source admin page: light/dark x 1400/390 x page states.
// Every name and stem below is synthetic. Output: __screenshots__/ (git-ignored).
import path from "node:path";
import fs from "node:fs";
import type { Page } from "@playwright/test";
import zh from "../../../locales/zh/app.json";
import { preparePage, settle, test } from "../theme_tokens/support";

const LANGS = ["en", "zh"] as const;
type Lang = (typeof LANGS)[number];
const tr = (lang: Lang, key: string): string => (lang === "zh" ? (zh as Record<string, string>)[key] : key);

const OUT = path.join(__dirname, "__screenshots__");
fs.mkdirSync(OUT, { recursive: true });

const PALETTES = [
  { name: "light", stored: "light" },
  { name: "dark", stored: "dark" },
];
const VIEWPORTS = [
  { name: "1400", width: 1400, height: 900 },
  { name: "390", width: 390, height: 844 },
];

const SOURCES = [
  {
    source_id: "synth-textbook",
    name: "SYNTH Linear Algebra, 4th ed. exercises",
    kind: "textbook",
    subject: "SYNTH math",
    kb_name: "synth-kb",
    document_key: "synth-doc",
    edition: "4",
    display_mode: "original",
    enabled: true,
    import_status: "",
    item_count: 24,
    active_count: 20,
    gradable_count: 11,
  },
  {
    source_id: "synth-workbook",
    name: "SYNTH workbook",
    kind: "workbook",
    subject: "SYNTH math",
    kb_name: null,
    document_key: null,
    edition: "",
    display_mode: "bilingual",
    enabled: false,
    import_status: "",
    item_count: 8,
    active_count: 8,
    gradable_count: 0,
  },
];

const STATS = {
  source_id: "synth-textbook",
  total: 24,
  by_status: { draft: 1, active: 20, stale: 3, retired: 0 },
  stale_count: 3,
  chapters: [
    { chapter_key: "ch01", chapter_label: "SYNTH Chapter 1", count: 9 },
    { chapter_key: "ch02", chapter_label: "SYNTH Chapter 2", count: 7 },
    { chapter_key: "ch03", chapter_label: "SYNTH Chapter 3", count: 5 },
    { chapter_key: "ch04", chapter_label: "SYNTH Chapter 4", count: 3 },
  ],
  with_usable_solution: 17,
  usable_solution_share: 17 / 24,
  with_any_solution: 20,
  any_solution_share: 20 / 24,
  gradable: 11,
  verifiability: { V1: 12, V2: 4, V3: 8 },
  verification: { pending: 3, verified: 13, failed: 1 },
};

const item = (n: number, over: Record<string, unknown> = {}) => ({
  item_id: `synth-item-${n}`,
  source_id: "synth-textbook",
  number_label: `1.${n}`,
  chapter_key: "ch01",
  chapter_label: "SYNTH Chapter 1",
  section: "",
  ordinal: n,
  stem: `SYNTH stem 1.${n}: a synthetic exercise used only for layout review, long enough to wrap onto a second line.`,
  stem_translated: "",
  options: [],
  qtype: n === 2 ? "proof" : n === 3 ? "choice" : "calculation",
  is_proof: n === 2,
  verifiability: n === 2 ? "V3" : "V1",
  difficulty: null,
  answer_status: "official",
  kind: "exercise",
  status: n === 4 ? "stale" : "active",
  page: 10 + n,
  gradable: n !== 2,
  ...over,
});

const ITEMS = [1, 2, 3, 4].map((n) => item(n));
const DETAIL = {
  item: { ...ITEMS[0], kp_labels: ["synth-kp-1"] },
  solutions: [
    {
      origin: "official",
      solution_ref: "",
      text: "SYNTH worked solution: step one, step two, done.",
      final_answer: "SYNTH-FINAL",
      accepted_answers: ["SYNTH-FINAL"],
      verification_status: "verified",
      method: "",
      report: "",
    },
  ],
};

async function stubQuestionBank(page: Page, sources: unknown[], lang: Lang) {
  await page.route(/\/api\/settings\/ui/, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ language: lang, response_language: lang }) }),
  );
  await page.route(/\/api\/auth\/status/, (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ enabled: false, authenticated: true, role: "admin", is_admin: true, username: "synth-admin" }),
    }),
  );
  await page.route(/\/api\/question-bank\//, (route) => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    let body: unknown = {};
    if (p.endsWith("/sources")) body = { sources };
    else if (p.endsWith("/books"))
      body = {
        books: [
          { kb_name: "synth-kb", document_key: "synth-doc", title: "SYNTH Linear Algebra", edition: "4" },
          { kb_name: "synth-kb-2", document_key: "synth-solutions", title: "SYNTH Linear Algebra solutions", edition: "" },
        ],
      };
    else if (p.endsWith("/stats")) body = STATS;
    else if (p.endsWith("/items")) body = { items: ITEMS, total: ITEMS.length, limit: 10, offset: 0 };
    else if (p.includes("/items/")) body = DETAIL;
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
}

for (const lang of LANGS) {
for (const viewport of VIEWPORTS) {
  for (const palette of PALETTES) {
    const tag = `${lang}-${palette.name}-${viewport.name}`;

    test(`list ${tag}`, async ({ page }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await preparePage(page, palette, "classic");
      await stubQuestionBank(page, SOURCES, lang);
      await page.goto("/admin/question-sources", { waitUntil: "load" });
      await page.getByTestId("source-list").waitFor();
      await settle(page);
      await page.screenshot({ path: path.join(OUT, `list--${tag}.png`), fullPage: true });
    });

    test(`stats and preview ${tag}`, async ({ page }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await preparePage(page, palette, "classic");
      await stubQuestionBank(page, SOURCES, lang);
      await page.goto("/admin/question-sources?source=synth-textbook", { waitUntil: "load" });
      await page.getByTestId("source-stats").waitFor();
      await page.getByText(tr(lang, "Check by chapter")).click();
      await page.getByTestId("item-preview").getByRole("button").nth(1).waitFor();
      await settle(page);
      await page.screenshot({ path: path.join(OUT, `stats--${tag}.png`), fullPage: true });

      // Item expanded with its solution shown (administrator preview).
      await page.getByTestId("item-preview").getByText("SYNTH stem 1.1", { exact: false }).first().click();
      await page.getByText(tr(lang, "Show solution")).click();
      await page.getByTestId("solution").waitFor();
      await settle(page);
      await page.screenshot({ path: path.join(OUT, `preview-solution--${tag}.png`), fullPage: true });
    });

    test(`empty state ${tag}`, async ({ page }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await preparePage(page, palette, "classic");
      await stubQuestionBank(page, [], lang);
      await page.goto("/admin/question-sources", { waitUntil: "load" });
      await page.getByTestId("empty-state").waitFor();
      await settle(page);
      await page.screenshot({ path: path.join(OUT, `empty--${tag}.png`), fullPage: true });
    });
  }
}
}
