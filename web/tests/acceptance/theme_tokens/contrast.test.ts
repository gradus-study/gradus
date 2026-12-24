// MIT-licensed project file (not derived from DeepTutor sources).
//
// WCAG 2.2 AA contrast for the colour tokens of every palette in
// app/themes/tokens.css: text pairs need 4.5:1, UI pairs (focus ring, input
// border, status colours used for icons) need 3:1. A palette is any rule block
// that sets --background. Translucent colours are composited over the palette's
// --background (surfaces) and then over their surface (foregrounds). Primary
// button hover uses --primary-hover with an opaque label over card/page.
//
// The upstream DeepTutor palettes are kept as they are, so their current
// failures are listed in KNOWN_FAILURES. The list must match exactly: fixing a
// pair means deleting its entry. Clarity and Radix (light/dark) must have none.
// Runs with the node tests (cwd = web/).

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

type RGBA = [number, number, number, number];

const TEXT = 4.5;
const UI = 3;

/** [foreground token, surface token, minimum ratio] */
const PAIRS: Array<[string, string, number]> = [
  ["--foreground", "--background", TEXT],
  ["--card-foreground", "--card", TEXT],
  ["--popover-foreground", "--popover", TEXT],
  ["--secondary-foreground", "--secondary", TEXT],
  ["--accent-foreground", "--accent", TEXT],
  ["--muted-foreground", "--background", TEXT],
  ["--muted-foreground", "--card", TEXT],
  ["--muted-foreground", "--muted", TEXT],
  ["--muted-foreground", "--popover", TEXT],
  ["--muted-foreground", "--secondary", TEXT],
  ["--primary-foreground", "--primary", TEXT],
  ["--primary", "--background", TEXT],
  ["--primary", "--card", TEXT],
  ["--primary", "--secondary", TEXT],
  ["--primary", "--muted", TEXT],
  ["--primary", "--accent", TEXT],
  ["--muted-foreground", "--accent", TEXT],
  ["--destructive", "--card", TEXT],
  ["--destructive-foreground", "--destructive", TEXT],
  ["--destructive", "--background", TEXT],
  ["--destructive-surface-foreground", "--destructive-surface", TEXT],
  ["--destructive-surface-foreground", "--background", TEXT],
  ["--destructive-surface-foreground", "--card", TEXT],
  ["--success-foreground", "--success-surface", TEXT],
  ["--warning-foreground", "--warning-surface", TEXT],
  ["--info-foreground", "--info-surface", TEXT],
  ["--success", "--success-surface", UI],
  ["--warning", "--warning-surface", UI],
  ["--info", "--info-surface", TEXT],
  ["--ring", "--background", UI],
  ["--input", "--background", UI],
  ["--success", "--background", UI],
  ["--warning", "--background", UI],
  ["--info", "--background", UI],
  ["--chart-1", "--popover", UI],
  ["--chart-2", "--popover", UI],
  ["--chart-3", "--popover", UI],
  ["--chart-4", "--popover", UI],
  ["--chart-5", "--popover", UI],
  ["--chart-6", "--popover", UI],
  ["--chart-7", "--popover", UI],
  ["--chart-8", "--popover", UI],
  ["--chart-9", "--popover", UI],
  ["--chart-10", "--popover", UI],
  ["--chart-11", "--popover", UI],
  ["--chart-12", "--popover", UI],
  ["--chart-13", "--popover", UI],
  ["--chart-14", "--popover", UI],
  ["--chart-15", "--popover", UI],
  ["--chart-16", "--popover", UI],
  ["--chart-9", "--background", UI],
  ["--chart-10", "--background", UI],
  ["--chart-11", "--background", UI],
  ["--chart-12", "--background", UI],
  ["--chart-13", "--background", UI],
  ["--chart-14", "--background", UI],
  ["--chart-15", "--background", UI],
  ["--chart-16", "--background", UI],
  ["--chart-9", "--card", UI],
  ["--chart-10", "--card", UI],
  ["--chart-11", "--card", UI],
  ["--chart-12", "--card", UI],
  ["--chart-13", "--card", UI],
  ["--chart-14", "--card", UI],
  ["--chart-15", "--card", UI],
  ["--chart-16", "--card", UI],
];

const HOVER_SURFACES = ["--card", "--background"];

// Upstream palettes, unchanged in this repository.
// Format: "<selector> <foreground> on <surface>".
const KNOWN_FAILURES = new Set<string>([
  ":root --primary on --muted", // 4.47
  ":root --primary on --accent", // 4.23
  ":root --input on --background", // 1.30
  ".dark --primary on --secondary", // 4.49
  ".dark --primary on --muted", // 4.49
  ".dark --primary on --accent", // 4.14
  ".dark --destructive on --card", // 3.66
  ".dark --destructive-foreground on --destructive", // 4.34
  ".dark --destructive on --background", // 4.05
  ".dark --input on --background", // 1.47
  ".theme-snow --primary on --accent", // 4.38
  ".theme-snow --muted-foreground on --accent", // 4.32
  ".theme-snow --input on --background", // 1.26
  ".theme-glass --primary-foreground on --primary", // 3.96
  ".theme-glass --primary on --card", // 4.27
  ".theme-glass --primary on --secondary", // 4.49
  ".theme-glass --primary on --muted", // 4.27
  ".theme-glass --primary on --accent", // 3.57
  ".theme-glass --destructive-foreground on --destructive", // 2.86
  ".theme-glass --input on --background", // 1.36
]);

const tokensCss = fs.readFileSync(path.join(process.cwd(), "app/themes/tokens.css"), "utf8");

function palettes(css: string): Map<string, Map<string, string>> {
  const out = new Map<string, Map<string, string>>();
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, "");
  for (const m of clean.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = m[1].trim().replace(/\s+/g, " ");
    const decls = new Map<string, string>();
    for (const d of m[2].matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) decls.set(d[1], d[2].trim());
    if (decls.has("--background")) out.set(selector, decls);
  }
  return out;
}

function parseColor(value: string): RGBA {
  const v = value.trim().toLowerCase();
  let m = /^#([0-9a-f]{3,8})$/.exec(v);
  if (m) {
    let h = m[1];
    if (h.length === 3 || h.length === 4) h = [...h].map((c) => c + c).join("");
    const n = (i: number) => parseInt(h.slice(i, i + 2), 16);
    return [n(0), n(2), n(4), h.length === 8 ? n(6) / 255 : 1];
  }
  m = /^rgba?\(([^)]+)\)$/.exec(v);
  if (m) {
    const parts = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
  }
  throw new Error(`unsupported colour: ${value}`);
}

function over(top: RGBA, bottom: RGBA): RGBA {
  const a = top[3];
  return [0, 1, 2].map((i) => top[i] * a + bottom[i] * (1 - a)).concat(1) as RGBA;
}

function luminance([r, g, b]: RGBA): number {
  const lin = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

export function contrast(a: RGBA, b: RGBA): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const found = palettes(tokensCss);

function measure(): Array<{ key: string; ratio: number; min: number }> {
  const rows: Array<{ key: string; ratio: number; min: number }> = [];
  for (const [selector, decls] of found) {
    const base = over(parseColor(decls.get("--background")!), [255, 255, 255, 1]);
    for (const [fg, bg, min] of PAIRS) {
      if (!decls.has(fg) || !decls.has(bg)) continue;
      const surface = over(parseColor(decls.get(bg)!), base);
      const ink = over(parseColor(decls.get(fg)!), surface);
      rows.push({ key: `${selector} ${fg} on ${bg}`, ratio: contrast(ink, surface), min });
    }
    for (const token of HOVER_SURFACES) {
      const backdrop = over(parseColor(decls.get(token)!), base);
      const surface = over(parseColor(decls.get("--primary-hover")!), backdrop);
      const ink = over(parseColor(decls.get("--primary-foreground")!), surface);
      rows.push({
        key: `${selector} --primary-foreground on --primary-hover over ${token}`,
        ratio: contrast(ink, surface),
        min: TEXT,
      });
    }
  }
  return rows;
}

test("contrast helper matches WCAG reference values", () => {
  assert.equal(contrast([0, 0, 0, 1], [255, 255, 255, 1]).toFixed(1), "21.0");
  assert.equal(contrast([118, 118, 118, 1], [255, 255, 255, 1]).toFixed(2), "4.54");
});

test("tokens.css has the four upstream palettes", () => {
  for (const s of [":root", ".dark", ".theme-snow", ".theme-glass"]) assert.ok(found.has(s), `palette ${s}`);
});

const CLARITY = [':root[data-skin="clarity"]', ':root[data-skin="clarity"].dark'];
const RADIX = [':root[data-skin="radix"]', ':root[data-skin="radix"].dark'];
const PROJECT_PALETTES = [...CLARITY, ...RADIX];

test("every palette defines a primary hover colour that reaches 4.5:1", () => {
  for (const [selector, decls] of found) {
    assert.ok(decls.get("--primary-hover"), `${selector} must define --primary-hover`);
  }
  const rows = measure().filter((r) => r.key.includes(" on --primary-hover "));
  assert.equal(rows.length, found.size * HOVER_SURFACES.length);
  assert.deepEqual(
    rows.filter((r) => r.ratio < TEXT).map((r) => `${r.key}: ${r.ratio.toFixed(2)}`),
    [],
  );
});

test("Clarity and Radix light/dark publish every pair and the complete Clarity contract", () => {
  const contract = new Set(CLARITY.flatMap(selector => [...found.get(selector)!.keys()]));
  for (const s of PROJECT_PALETTES) {
    const decls = found.get(s);
    assert.ok(decls, `palette ${s}`);
    if (RADIX.includes(s)) {
      for (const token of contract) {
        assert.ok(decls.has(token), `${s} must publish ${token}`);
      }
    }
    for (const [fg, bg] of PAIRS) {
      assert.ok(decls.has(fg) && decls.has(bg), `${s} must define ${fg} and ${bg}`);
    }
  }
});

test("Clarity and Radix have no contrast failures or recorded exceptions", () => {
  const rows = measure().filter((r) => PROJECT_PALETTES.some((s) => r.key.startsWith(`${s} `)));
  assert.equal(rows.length, PROJECT_PALETTES.length * (PAIRS.length + HOVER_SURFACES.length));
  const failing = rows
    .filter((r) => r.ratio < r.min)
    .map((r) => `${r.key}: ${r.ratio.toFixed(2)}`);
  assert.deepEqual(failing, []);
  assert.deepEqual([...KNOWN_FAILURES].filter((k) => /clarity|radix/.test(k)), []);
});

test("Clarity and Radix --input and --ring reach 3:1 on every control surface", () => {
  for (const selector of PROJECT_PALETTES) {
    const decls = found.get(selector)!;
    const base = over(parseColor(decls.get("--background")!), [255, 255, 255, 1]);
    for (const surfaceToken of [
      "--background",
      "--card",
      "--popover",
      "--secondary",
      "--muted",
      "--accent",
    ]) {
      const surface = over(parseColor(decls.get(surfaceToken)!), base);
      for (const token of ["--input", "--ring"]) {
        const border = over(parseColor(decls.get(token)!), surface);
        const ratio = contrast(border, surface);
        assert.ok(
          ratio >= UI,
          `${selector} ${token} on ${surfaceToken}: ${ratio.toFixed(2)} < ${UI}`,
        );
      }
    }
  }
});

test("Radix keeps the documented AA substitutions and separate link text", () => {
  const expected = [
    {
      "--input": "#8b8d98",
      "--ring": "#0090ff",
      "--primary": "#0d74ce",
      "--primary-foreground": "#ffffff",
      "--link": "#0d74ce",
      "--warning": "#4f3422",
    },
    {
      "--input": "#696e77",
      "--ring": "#2870bd",
      "--primary": "#0090ff",
      "--primary-foreground": "#111113",
      "--link": "#70b8ff",
      "--warning": "#ffca16",
    },
  ];
  for (const [index, selector] of RADIX.entries()) {
    const decls = found.get(selector)!;
    for (const [token, value] of Object.entries(expected[index])) {
      assert.equal(decls.get(token), value, `${selector} ${token}`);
    }
    for (const token of ["--background", "--card", "--secondary", "--muted", "--accent"]) {
      assert.ok(
        contrast(parseColor(decls.get("--link")!), parseColor(decls.get(token)!)) >= TEXT,
        `${selector} link on ${token}`,
      );
    }
  }
});

test("Radix colours come only from the cited reference and official scales", () => {
  const referenceColours = [
    "#fcfcfd #f9f9fb #1c2024 #60646c #d9d9e0 #8b8d98 #0d74ce #113264 #ffffff #c2e5ff #d5efff #0090ff #218358 #4f3422 #ce2c31",
    "#111113 #18191b #edeef0 #b0b4ba #363a3f #696e77 #0090ff #70b8ff #004074 #003362 #2870bd #3dd68c #ffca16 #ff9592",
  ];
  for (const [index, selector] of RADIX.entries()) {
    const allowed = new Set(referenceColours[index].split(" "));
    for (const [token, value] of found.get(selector)!) {
      for (const colour of value.match(/#[0-9a-f]+/gi) ?? []) {
        assert.ok(allowed.has(colour), `${selector} ${token}: uncited ${colour}`);
      }
      assert.doesNotMatch(value, /\b(?:rgba?|hsla?|oklch|color-mix)\(/, `${selector} ${token}`);
    }
  }
});

test("--input is never weaker than --border against the page background", () => {
  for (const [selector, decls] of found) {
    const base = over(parseColor(decls.get("--background")!), [255, 255, 255, 1]);
    const input = contrast(over(parseColor(decls.get("--input")!), base), base);
    const border = contrast(over(parseColor(decls.get("--border")!), base), base);
    assert.ok(
      input + 1e-9 >= border,
      `${selector}: --input ${input.toFixed(3)} < --border ${border.toFixed(3)}`,
    );
  }
});

test("every palette meets WCAG AA except the recorded upstream failures", () => {
  const rows = measure();
  const failing = rows.filter((r) => r.ratio < r.min);
  const report = failing.map((r) => `${r.key}: ${r.ratio.toFixed(2)} < ${r.min}`).join("\n");
  const unexpected = failing.filter((r) => !KNOWN_FAILURES.has(r.key));
  assert.deepEqual(unexpected.map((r) => r.key), [], `new contrast failures:\n${report}`);
  const failingKeys = new Set(failing.map((r) => r.key));
  const fixed = [...KNOWN_FAILURES].filter((k) => !failingKeys.has(k));
  assert.deepEqual(fixed, [], "these pairs now pass; delete them from KNOWN_FAILURES");
});
