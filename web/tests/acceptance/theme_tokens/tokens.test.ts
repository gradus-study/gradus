// Theme token contract: the semantic token layer (app/themes/tokens.css), the
// Tailwind references to it (with fallbacks that keep the pre-token values),
// Runs with the node tests (cwd = web/).

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const WEB = process.cwd();
const nodeRequire = createRequire(path.join(WEB, "package.json"));

const read = (rel: string): string => fs.readFileSync(path.join(WEB, rel), "utf8");
const exists = (rel: string): boolean => fs.existsSync(path.join(WEB, rel));

/** Every `--name: value;` declaration in a CSS text, in order. */
function declarations(css: string): Array<[string, string]> {
  const out: Array<[string, string]> = [];
  const re = /(--[A-Za-z0-9_-]+)\s*:\s*([^;{}]+);/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(css)) !== null) out.push([m[1], m[2].trim()]);
  return out;
}

/** Index of the first comma at paren depth 0, or -1. */
function topLevelComma(s: string): number {
  let depth = 0;
  for (let i = 0; i < s.length; i++) {
    if (s[i] === "(") depth++;
    else if (s[i] === ")") depth--;
    else if (s[i] === "," && depth === 0) return i;
  }
  return -1;
}

/**
 * Replace each var(--x, fallback) by its fallback (recursively). A var() with no
 * fallback is kept and its name reported in `bare`.
 */
function resolveVars(input: string): { value: string; bare: string[] } {
  let out = "";
  const bare: string[] = [];
  let i = 0;
  while (i < input.length) {
    const idx = input.indexOf("var(", i);
    if (idx < 0) {
      out += input.slice(i);
      break;
    }
    out += input.slice(i, idx);
    let depth = 0;
    let j = idx + 3;
    for (; j < input.length; j++) {
      if (input[j] === "(") depth++;
      else if (input[j] === ")") {
        depth--;
        if (depth === 0) break;
      }
    }
    const inner = input.slice(idx + 4, j);
    const comma = topLevelComma(inner);
    if (comma >= 0) {
      const name = inner.slice(0, comma).trim();
      const sub = resolveVars(inner.slice(comma + 1).trim());
      out += sub.value;
      bare.push(...sub.bare);
      void name;
    } else {
      const name = inner.trim();
      bare.push(name);
      out += `var(${name})`;
    }
    i = j + 1;
  }
  return { value: out, bare };
}

/** Names defined anywhere the app defines CSS variables. */
function definedNames(): Set<string> {
  const names = new Set<string>();
  const sources = [
    exists("app/themes/tokens.css") ? read("app/themes/tokens.css") : "",
    read("app/globals.css"),
  ];
  for (const css of sources) for (const [n] of declarations(css)) names.add(n);
  const layout = read("app/layout.tsx");
  for (const m of layout.matchAll(/variable:\s*"(--[A-Za-z0-9_-]+)"/g)) names.add(m[1]);
  return names;
}

const tailwindConfig = nodeRequire(path.join(WEB, "tailwind.config.js")) as {
  theme: { extend?: Record<string, unknown>; [k: string]: unknown };
};
const extend = (tailwindConfig.theme.extend ?? {}) as Record<string, any>;
const defaults = nodeRequire("tailwindcss/defaultTheme") as Record<string, any>;
const resolved = Object.fromEntries(
  ["fontFamily", "colors", "borderRadius", "boxShadow", "fontSize"].map((key) => [
    key,
    { ...defaults[key], ...(tailwindConfig.theme[key] as Record<string, unknown> | undefined), ...extend[key] },
  ]),
);

// ---- Values the app rendered before the token layer existed ----

// sans/serif changed by design when the fonts became self-hosted (see fonts.test.ts):
// Tailwind now only points at the token, whose stack lives in tokens.css.
const HEAD_FONT_FAMILY: Record<string, string[]> = {
  sans: ["sans-serif"],
  serif: ["serif"],
  mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Monaco", "Consolas", '"Liberation Mono"', '"Courier New"', "monospace"],
};

const HEAD_BORDER_RADIUS: Record<string, string> = {
  none: "0px",
  sm: "0.125rem",
  DEFAULT: "0.25rem",
  md: "0.375rem",
  lg: "0.5rem",
  xl: "0.75rem",
  "2xl": "1rem",
  "3xl": "1.5rem",
  full: "9999px",
};

const HEAD_BOX_SHADOW: Record<string, string> = {
  sm: "0 1px 2px 0 rgb(0 0 0 / 0.05)",
  DEFAULT: "0 1px 3px 0 rgb(0 0 0 / 0.1), 0 1px 2px -1px rgb(0 0 0 / 0.1)",
  md: "0 4px 6px -1px rgb(0 0 0 / 0.1), 0 2px 4px -2px rgb(0 0 0 / 0.1)",
  lg: "0 10px 15px -3px rgb(0 0 0 / 0.1), 0 4px 6px -4px rgb(0 0 0 / 0.1)",
  xl: "0 20px 25px -5px rgb(0 0 0 / 0.1), 0 8px 10px -6px rgb(0 0 0 / 0.1)",
  "2xl": "0 25px 50px -12px rgb(0 0 0 / 0.25)",
  inner: "inset 0 2px 4px 0 rgb(0 0 0 / 0.05)",
  none: "none",
};

const HEAD_FONT_SIZE: Record<string, [string, string]> = {
  xs: ["0.75rem", "1rem"],
  sm: ["0.875rem", "1.25rem"],
  base: ["1rem", "1.5rem"],
  lg: ["1.125rem", "1.75rem"],
  xl: ["1.25rem", "1.75rem"],
  "2xl": ["1.5rem", "2rem"],
  "3xl": ["1.875rem", "2.25rem"],
  "4xl": ["2.25rem", "2.5rem"],
  "5xl": ["3rem", "1"],
  "6xl": ["3.75rem", "1"],
  "7xl": ["4.5rem", "1"],
  "8xl": ["6rem", "1"],
  "9xl": ["8rem", "1"],
};

/** The 28 custom colour leaves that existed before the token layer (Tailwind class names must not change). */
const COLOR_LEAVES = [
  "border", "input", "ring", "background", "foreground",
  "primary.DEFAULT", "primary.foreground",
  "secondary.DEFAULT", "secondary.foreground",
  "destructive.DEFAULT", "destructive.foreground",
  "muted.DEFAULT", "muted.foreground",
  "accent.DEFAULT", "accent.foreground",
  "popover.DEFAULT", "popover.foreground",
  "card.DEFAULT", "card.foreground",
  "success.DEFAULT", "success.foreground", "success.surface",
  "warning.DEFAULT", "warning.foreground", "warning.surface",
  "info.DEFAULT", "info.foreground", "info.surface",
];

const COLOR_SHAPE = "color-mix(in srgb, VAR calc(<alpha-value> * 100%), transparent)";

function leafOf(obj: Record<string, any>, dotted: string): unknown {
  return dotted.split(".").reduce<any>((acc, k) => (acc == null ? undefined : acc[k]), obj);
}

function flattenStrings(value: unknown): string[] {
  if (typeof value === "string") return [value];
  if (Array.isArray(value)) return value.flatMap(flattenStrings);
  if (value && typeof value === "object") return Object.values(value).flatMap(flattenStrings);
  return [];
}

// ---- Tests ----

test("tokens.css exists and is imported by the app", () => {
  assert.ok(exists("app/themes/tokens.css"), "app/themes/tokens.css must exist");
  const importers = read("app/globals.css") + read("app/layout.tsx");
  assert.match(importers, /themes\/tokens\.css/, "tokens.css must be imported (globals.css or layout.tsx)");
});

test("tokens.css defines radius, shadow, font-size, font-family and colour tokens", () => {
  const decls = declarations(read("app/themes/tokens.css"));
  const count = (re: RegExp) => decls.filter(([n]) => re.test(n)).length;
  assert.ok(count(/radius/) >= 3, "need >= 3 radius tokens");
  assert.ok(count(/shadow/) >= 3, "need >= 3 shadow tokens");
  assert.ok(count(/size/) >= 5, "need >= 5 font-size tokens");
  assert.ok(count(/font/) >= 3, "need >= 3 font-family tokens");
  const colourLike = decls.filter(
    ([n, v]) =>
      !/radius|shadow|size|font/.test(n) &&
      /^(#|rgba?\(|hsla?\(|color-mix|var\(|transparent|currentcolor)/i.test(v),
  );
  assert.ok(colourLike.length >= 14, `need >= 14 colour tokens, found ${colourLike.length}`);
});

test("tokens.css defines --font-mono as the current effective fallback stack", () => {
  const decls = new Map(declarations(read("app/themes/tokens.css")));
  assert.ok(decls.has("--font-mono"), "--font-mono must be defined in tokens.css");
  assert.equal(decls.get("--font-mono")!.replace(/\s+/g, " "), "ui-monospace, monospace");
});

test("globals.css no longer references the undefined --font-geist-mono and uses var(--font-mono)", () => {
  const css = read("app/globals.css");
  assert.doesNotMatch(css, /--font-geist-mono/);
  assert.match(css, /font-family:\s*var\(--font-mono/);
});

test("every visual theme publishes the complete semantic token contract", () => {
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
  for (const selector of selectors) {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const block =
      tokens.match(new RegExp(`${escaped}\\s*\\{([^}]+)\\}`))?.[1] ?? "";
    assert.ok(block, `missing theme block ${selector}`);
    for (const token of requiredTokens) {
      assert.match(block, new RegExp(`${token}\\s*:`), `${selector} is missing ${token}`);
    }
  }
});

test("reduced-motion and keyboard focus policies are global", () => {
  const css = read("app/globals.css");
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
  assert.match(css, /:focus-visible/);
  assert.match(css, /--motion-fast:\s*120ms/);
  assert.match(css, /--motion-base:\s*180ms/);
  assert.match(css, /--motion-slow:\s*240ms/);
});

test("tailwind fontFamily sans/serif/mono keep their stacks after fallback resolution", () => {
  for (const key of Object.keys(HEAD_FONT_FAMILY)) {
    const got = (resolved.fontFamily[key] as string[]).map((s) => resolveVars(s).value);
    assert.deepEqual(got, HEAD_FONT_FAMILY[key], `fontFamily.${key}`);
  }
});

test("tailwind fontFamily sans/serif reference their font tokens", () => {
  const sans = extend.fontFamily?.sans ?? [];
  const serif = extend.fontFamily?.serif ?? [];
  assert.ok(sans.length && serif.length, "fontFamily.sans / serif must stay defined");
  assert.ok(flattenStrings(sans).some((s: string) => s.includes("var(--font-sans")), "fontFamily.sans must reference --font-sans");
  assert.ok(flattenStrings(serif).some((s: string) => s.includes("var(--font-serif")), "fontFamily.serif must reference --font-serif");
});

test("tailwind colours keep the 28 HEAD leaves and the alpha-preserving shape", () => {
  for (const leaf of COLOR_LEAVES) {
    const value = leafOf(resolved.colors, leaf);
    assert.equal(typeof value, "string", `colors.${leaf} must exist`);
    const r = resolveVars(value as string);
    const shape = r.value.replace(/var\(--[A-Za-z0-9_-]+\)/g, "VAR");
    assert.equal(shape, COLOR_SHAPE, `colors.${leaf} shape`);
    for (const name of r.bare) {
      assert.ok(definedNames().has(name), `colors.${leaf} references undefined ${name}`);
    }
  }
});

for (const key of ["borderRadius", "boxShadow", "fontSize"] as const) {
  test(`tailwind ${key} is defined in theme.extend and references variables`, () => {
    const raw = extend[key];
    assert.ok(raw && typeof raw === "object", `theme.extend.${key} must be defined`);
    if (key === "fontSize") {
      for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
        const first = Array.isArray(v) ? v[0] : v;
        assert.ok(String(first).includes("var(--"), `fontSize.${k} size must reference a variable`);
      }
    } else {
      for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
        assert.ok(String(v).includes("var(--"), `${key}.${k} must reference a variable`);
      }
    }
  });

  test(`tailwind ${key} keeps HEAD values after fallback resolution`, () => {
    const head = key === "borderRadius" ? HEAD_BORDER_RADIUS : key === "boxShadow" ? HEAD_BOX_SHADOW : HEAD_FONT_SIZE;
    const got = resolved[key] as Record<string, unknown>;
    for (const [k, expected] of Object.entries(head)) {
      const v = got[k];
      if (key === "fontSize") {
        const arr = v as [string, { lineHeight: string }];
        assert.equal(resolveVars(arr[0]).value, (expected as [string, string])[0], `fontSize.${k} size`);
        assert.equal(resolveVars(arr[1].lineHeight).value, (expected as [string, string])[1], `fontSize.${k} lineHeight`);
      } else {
        assert.equal(resolveVars(v as string).value, expected, `${key}.${k}`);
      }
    }
  });
}
