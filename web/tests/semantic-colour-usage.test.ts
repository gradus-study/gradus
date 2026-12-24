// MIT-licensed project file (not derived from DeepTutor sources).
//
// Page-level source guard for the Clarity review: knowledge
// components, the context-budget chip and the workspace pages must draw colour
// from semantic tokens, never from Tailwind's numbered palette utilities
// (`text-red-500`, `bg-amber-100`, `dark:bg-zinc-800`, `hover:!bg-rose-500/10`,
// `[&>svg]:text-red-500`, …). White/black stay allowed because they sit on
// media and on user-chosen swatches, where the page theme is not the
// surrounding surface.
// Runs with the node tests (cwd = web/).

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";

const ROOT = process.cwd();
const SOURCE = /\.(?:ts|tsx)$/;
const PALETTE =
  "red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|slate|gray|zinc|neutral|stone";
const UTILITY_PREFIX =
  "bg|text|border|ring|from|via|to|fill|stroke|divide|placeholder|decoration|outline|accent|shadow";
const RAW_UTILITY = new RegExp(
  `(?:^|[\\s"'\`])(?:[a-z-]+:|\\[[^\\]]*\\]:)*!?(?:${UTILITY_PREFIX})-(?:${PALETTE})-\\d{2,3}(?:\\/(?:\\d+|\\[[^\\]]+\\]))?`,
);

function files(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const target = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...files(target));
    else if (SOURCE.test(entry.name)) out.push(target);
  }
  return out;
}

const scopes = [
  path.join(ROOT, "components/knowledge"),
  path.join(ROOT, "components/chat/home/ContextBudgetChip.tsx"),
  path.join(ROOT, "app/(workspace)"),
].flatMap((target) =>
  fs.statSync(target).isDirectory() ? files(target) : [target],
);

test("knowledge, the budget chip and workspace pages use no numbered Tailwind palette utilities", () => {
  const violations: string[] = [];
  for (const file of scopes) {
    const relative = path.relative(ROOT, file).replaceAll("\\", "/");
    fs.readFileSync(file, "utf8")
      .split("\n")
      .forEach((line, index) => {
        if (RAW_UTILITY.test(line)) {
          violations.push(`${relative}:${index + 1}: ${line.trim()}`);
        }
      });
  }
  assert.deepEqual(violations, []);
});

test("the palette guard catches important-prefixed and arbitrary-variant utilities", () => {
  const caught = [
    "bg-amber-100",
    "dark:bg-zinc-800",
    "hover:!bg-rose-500/10",
    "!text-amber-500",
    "dark:hover:!bg-zinc-800",
    "[&>svg]:text-red-500",
    "[&:not(:last-child)]:border-red-200",
    "sm:[&>svg]:fill-emerald-400",
  ];
  for (const sample of caught) {
    assert.ok(RAW_UTILITY.test(`class="${sample}"`), `should catch ${sample}`);
  }
  const allowed = [
    "text-[var(--foreground)]",
    "bg-muted",
    "hover:bg-accent",
    "border-input",
    "bg-warning-surface",
    "text-destructive-surface-foreground",
    "bg-[rgb(var(--dt-ink,55_53_47)/0.05)]",
  ];
  for (const sample of allowed) {
    assert.ok(!RAW_UTILITY.test(`class="${sample}"`), `should allow ${sample}`);
  }
});

test("the context-budget chip declares no literal colours", () => {
  const code = fs
    .readFileSync(path.join(ROOT, "components/chat/home/ContextBudgetChip.tsx"), "utf8")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/^\s*\/\/.*$/gm, "");
  assert.deepEqual(code.match(/#[0-9a-f]{3,8}\b/gi) ?? [], []);
  assert.deepEqual(code.match(/\brgba?\(/gi) ?? [], []);
});

test("form boundaries that need 3:1 draw with --input", () => {
  const read = (rel: string) =>
    fs.readFileSync(path.join(ROOT, rel), "utf8");
  assert.match(read("components/chat/home/ChatComposer.tsx"), /border-\[var\(--input\)\]/);
  assert.match(read("features/ui-layout/tm/tm.css"), /var\(--input\)/);
  assert.match(read("features/ui-layout/modern/modern.css"), /border-color:\s*var\(--input\)/);
  assert.match(
    read("features/question-sources/components/SourceFormDialog.tsx"),
    /border border-input/,
  );
});

test("the command palette and floating panels draw with overlay and shadow tokens", () => {
  const css = fs.readFileSync(path.join(ROOT, "features/ui-layout/modern/modern.css"), "utf8");
  assert.match(css, /\.dt-palette-backdrop\s*\{[^}]*background:\s*var\(--overlay\)/);
  assert.match(css, /\.dt-tray-popover\s*\{[^}]*var\(--shadow-raised\)/);
});

test("the auth shell keeps a 16px phone gutter", () => {
  const layout = fs.readFileSync(path.join(ROOT, "app/(auth)/layout.tsx"), "utf8");
  assert.match(layout, /className="[^"]*\bpx-4\b[^"]*"/);
});

test("the phone bar shows the fixed Gradus wordmark, never the old brand", () => {
  const wordmark = fs.readFileSync(path.join(ROOT, "components/layout/Wordmark.tsx"), "utf8");
  assert.match(wordmark, /export const PRODUCT_NAME = "Gradus";/);
  assert.match(wordmark, /translate="no"/);

  /* Comments legitimately talk about replacing the DeepTutor logo, so strip
     them before checking that no rendered string sneaks the old name back in. */
  const shell = fs
    .readFileSync(path.join(ROOT, "components/layout/AppShell.tsx"), "utf8")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/^\s*\/\/.*$/gm, "");
  /* Several phone-only elements use `md:hidden`; the 44px `h-11` row is the
     top bar. */
  const phoneBar = shell.match(/className="flex h-11[^"]*\bmd:hidden"[^>]*>([\s\S]*?)<\/div>/)?.[1] ?? "";
  assert.ok(phoneBar.length > 0, "could not locate the md:hidden phone bar");
  assert.match(phoneBar, /<Wordmark \/>/);
  assert.doesNotMatch(phoneBar, /DeepTutor/);
  assert.doesNotMatch(phoneBar, /next\/image|<Image\b|logo/i);
});
