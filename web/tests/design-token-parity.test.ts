// Modified by the Gradus project, 2026.
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";

const read = (rel: string) =>
  fs.readFileSync(path.resolve(process.cwd(), rel), "utf8");
const css = read("app/globals.css");
const tokens = read("app/themes/tokens.css");
const selectors = [
  ":root",
  ".dark",
  ".theme-snow",
  ".theme-glass",
  ':root[data-skin="clarity"]',
  ':root[data-skin="clarity"].dark',
  ':root[data-skin="radix"]',
  ':root[data-skin="radix"].dark',
];
const requiredTokens = [
  "--background",
  "--foreground",
  "--card",
  "--primary",
  "--muted",
  "--destructive",
  "--destructive-surface",
  "--destructive-surface-foreground",
  "--success",
  "--success-surface",
  "--warning",
  "--warning-surface",
  "--info",
  "--info-surface",
  "--chart-1",
  "--chart-8",
  "--chart-9",
  "--chart-10",
  "--chart-11",
  "--chart-12",
  "--chart-13",
  "--chart-14",
  "--chart-15",
  "--chart-16",
  "--surface-raised",
  "--shadow-raised",
];

test("every visual theme publishes the complete semantic token contract", () => {
  for (const selector of selectors) {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const block =
      tokens.match(new RegExp(`${escaped}\\s*\\{([^}]+)\\}`))?.[1] ?? "";
    assert.ok(block, `missing theme block ${selector}`);
    for (const token of requiredTokens) {
      assert.match(
        block,
        new RegExp(`${token}\\s*:`),
        `${selector} is missing ${token}`,
      );
    }
  }
});

test("reduced-motion and keyboard focus policies are global", () => {
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
  assert.match(css, /:focus-visible/);
  assert.match(css, /--motion-fast:\s*120ms/);
  assert.match(css, /--motion-base:\s*180ms/);
  assert.match(css, /--motion-slow:\s*240ms/);
});

test("the skin-level scale tokens are published for the deeptutor skin", () => {
  const block =
    tokens.match(/:root,\s*\[data-skin="deeptutor"\]\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.ok(block, "missing :root, [data-skin=\"deeptutor\"] block");
  for (const group of [
    ["--radius-sm", "--radius-base", "--radius-3xl"],
    ["--shadow-sm", "--shadow-base", "--shadow-2xl", "--shadow-inner"],
    ["--font-size-xs", "--font-size-base", "--font-size-9xl"],
    ["--line-height-xs", "--line-height-base", "--line-height-9xl"],
  ]) {
    for (const token of group) {
      assert.match(block, new RegExp(`${token}\\s*:`), `missing ${token}`);
    }
  }
  assert.match(block, /--font-mono:\s*ui-monospace, monospace;/);
});

test("globals.css reads --font-mono instead of the undefined --font-geist-mono", () => {
  assert.doesNotMatch(css, /--font-geist-mono/);
  assert.match(css, /font-family:\s*var\(--font-mono\)/);
});

test("data-skin is written to <html> from the deeptutor-skin key, default clarity", () => {
  const registry = read("lib/theme-skins.ts");
  assert.match(registry, /SKIN_STORAGE_KEY = "deeptutor-skin"/);
  assert.match(registry, /SKIN_ATTRIBUTE = "data-skin"/);
  assert.match(registry, /DEFAULT_SKIN: Skin = "clarity"/);
  assert.match(registry, /SKINS: readonly Skin\[\] = \["clarity", "deeptutor", "radix"\]/);
  const script = read("components/ThemeScript.tsx");
  assert.match(script, /SKIN_STORAGE_KEY/);
  assert.match(script, /SKIN_ATTRIBUTE/);
  assert.match(read("lib/theme.ts"), /initializeSkin\(\)/);
});
