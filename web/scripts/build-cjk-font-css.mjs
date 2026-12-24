#!/usr/bin/env node
// MIT-licensed project file (not derived from DeepTutor sources).
//
// Writes app/themes/fonts/<family>.css from the Fontsource CJK packages.
//
// Fontsource's Noto Sans SC / Noto Serif SC CSS splits each font into ~100
// unicode-range slices, so the browser only downloads the slices a page uses.
// This script copies those @font-face rules with two changes:
//
// 1. Emoji. Several slices claim emoji code points (✅, ⭐, 🎉, flags). Noto CJK
//    has monochrome glyphs for them, and because the CJK family sits before the
//    system emoji font in the stack, emoji would render as black outlines. The
//    code points matching isStrippedCodePoint() (Emoji_Presentation plus the
//    regional indicators) are removed from unicode-range; text-style symbols
//    such as ★ ✓ ❶ ♪ ⬅ stay. A rule whose range becomes empty is dropped.
// 2. Chinese punctuation. Inter (first in the sans stack) and Source Serif 4
//    cover “ ” ‘ ’ … —, so Chinese text would get narrow Latin glyphs. For each
//    package an extra family (PUNCTUATION_FAMILY) covers only those code points:
//    the sans one tries the system PingFang SC via local() before the Noto
//    slice, the serif one uses the Noto Serif slice. tokens.css puts it before
//    the Latin face under :lang(zh) only, so the English UI keeps Inter's quotes.
//
// src points at the package's woff2 files by a relative path into
// web/node_modules; the bundler copies them to /_next/static/media.
//
// Usage: node scripts/build-cjk-font-css.mjs [--check]
//   --check  exit 1 if the committed CSS differs from what would be written.

import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const outDir = path.join(webRoot, "app", "themes", "fonts");
// Relative, so both webpack and Turbopack resolve it as a plain file.
const NODE_MODULES_FROM_OUT = "../../../node_modules";

export const PACKAGES = ["@fontsource-variable/noto-sans-sc", "@fontsource-variable/noto-serif-sc"];

/** Full-width in Chinese, narrow in the Latin faces: ‘ ’ “ ” … — */
export const PUNCTUATION = [0x2014, 0x2018, 0x2019, 0x201c, 0x201d, 0x2026];

const PUNCTUATION_FAMILY = {
  "@fontsource-variable/noto-sans-sc": "Gradus CJK Punctuation",
  "@fontsource-variable/noto-serif-sc": "Gradus CJK Punctuation Serif",
};

/** System faces tried before the Noto slice, per weight band (sans only). */
const PUNCTUATION_LOCAL = {
  "@fontsource-variable/noto-sans-sc": [
    { weight: "100 500", names: ["PingFang SC", "PingFang SC Regular", "PingFangSC-Regular"] },
    { weight: "600 900", names: ["PingFang SC Semibold", "PingFangSC-Semibold"] },
  ],
  "@fontsource-variable/noto-serif-sc": [{ weight: "100 900", names: [] }],
};

const EMOJI_PRESENTATION = /\p{Emoji_Presentation}/u;

/** Code points left to the system emoji font. Keep in sync with fonts.test.ts. */
export function isStrippedCodePoint(cp) {
  return (cp >= 0x1f1e6 && cp <= 0x1f1ff) || EMOJI_PRESENTATION.test(String.fromCodePoint(cp));
}

function parseRange(token) {
  const m = /^U\+([0-9a-f]+)(?:-([0-9a-f]+))?$/i.exec(token.trim());
  if (!m) throw new Error(`unexpected unicode-range token: ${token}`);
  const lo = parseInt(m[1], 16);
  return [lo, m[2] ? parseInt(m[2], 16) : lo];
}

function formatRange([lo, hi]) {
  const hex = (n) => n.toString(16);
  return lo === hi ? `U+${hex(lo)}` : `U+${hex(lo)}-${hex(hi)}`;
}

/** Remove stripped code points from one inclusive range, keeping runs as ranges. */
function strip([lo, hi]) {
  const out = [];
  let start = -1;
  for (let cp = lo; cp <= hi + 1; cp++) {
    const keep = cp <= hi && !isStrippedCodePoint(cp);
    if (keep && start < 0) start = cp;
    if (!keep && start >= 0) {
      out.push([start, cp - 1]);
      start = -1;
    }
  }
  return out;
}

function indent(body) {
  return body
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => `  ${line}`)
    .join("\n");
}

export function render(pkg) {
  const pkgDir = path.join(webRoot, "node_modules", ...pkg.split("/"));
  const version = JSON.parse(readFileSync(path.join(pkgDir, "package.json"), "utf8")).version;
  const css = readFileSync(path.join(pkgDir, "index.css"), "utf8");
  const rules = [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)].map((m) => m[1]);
  if (rules.length === 0) throw new Error(`${pkg}: no @font-face rules found`);
  const blocks = [];
  const punctuationSlices = new Map(); // url -> code points
  let dropped = 0;
  for (const body of rules) {
    const rangeMatch = /unicode-range:\s*([^;]+);/.exec(body);
    const srcMatch = /url\(\.\/files\/([^)]+)\)/.exec(body);
    if (!rangeMatch || !srcMatch) throw new Error(`${pkg}: @font-face without unicode-range or src`);
    const url = `${NODE_MODULES_FROM_OUT}/${pkg}/files/${srcMatch[1]}`;
    const ranges = rangeMatch[1].split(",").map(parseRange);
    for (const cp of PUNCTUATION) {
      if (ranges.some(([lo, hi]) => cp >= lo && cp <= hi)) {
        punctuationSlices.set(url, [...(punctuationSlices.get(url) ?? []), cp]);
      }
    }
    const kept = ranges.flatMap(strip);
    if (kept.length === 0) {
      dropped += 1;
      continue;
    }
    const rewritten = body
      .replace(srcMatch[0], `url(${url})`)
      .replace(rangeMatch[0], `unicode-range: ${kept.map(formatRange).join(",")};`);
    blocks.push(`@font-face {\n${indent(rewritten)}\n}`);
  }
  const covered = [...punctuationSlices.values()].flat();
  const missing = PUNCTUATION.filter((cp) => !covered.includes(cp));
  if (missing.length) throw new Error(`${pkg}: no slice covers ${missing.map((c) => c.toString(16))}`);
  const punctuation = [];
  for (const [url, cps] of punctuationSlices) {
    for (const band of PUNCTUATION_LOCAL[pkg]) {
      const src = [...band.names.map((n) => `local("${n}")`), `url(${url}) format('woff2-variations')`].join(", ");
      punctuation.push(
        [
          "@font-face {",
          `  font-family: '${PUNCTUATION_FAMILY[pkg]}';`,
          "  font-style: normal;",
          "  font-display: swap;",
          `  font-weight: ${band.weight};`,
          `  src: ${src};`,
          `  unicode-range: ${cps.map((c) => formatRange([c, c])).join(",")};`,
          "}",
        ].join("\n"),
      );
    }
  }
  const header = [
    "/*",
    " * MIT-licensed project file (not derived from DeepTutor sources).",
    ` * Generated by scripts/build-cjk-font-css.mjs from ${pkg}@${version}; do not edit.`,
    " * The CSS rules come from Fontsource (MIT); the font files are under the SIL Open",
    " * Font License 1.1 (see THIRD_PARTY_NOTICES.md). Emoji code points are removed from",
    ` * unicode-range so they stay with the system emoji font (${dropped} rule(s) dropped).`,
    ` * The last rules declare '${PUNCTUATION_FAMILY[pkg]}' for Chinese punctuation.`,
    " */",
  ].join("\n");
  return `${header}\n\n${blocks.join("\n\n")}\n\n${punctuation.join("\n\n")}\n`;
}

export function outputPath(pkg) {
  return path.join(outDir, `${pkg.split("/").pop()}.css`);
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const check = process.argv.includes("--check");
  let stale = false;
  mkdirSync(outDir, { recursive: true });
  for (const pkg of PACKAGES) {
    const file = outputPath(pkg);
    const next = render(pkg);
    let current = "";
    try {
      current = readFileSync(file, "utf8");
    } catch {
      current = "";
    }
    if (check) {
      if (current !== next) {
        console.error(`${path.relative(webRoot, file)} is out of date; run node scripts/build-cjk-font-css.mjs`);
        stale = true;
      }
    } else if (current !== next) {
      writeFileSync(file, next, "utf8");
      console.log(`wrote ${path.relative(webRoot, file)}`);
    }
  }
  if (stale) process.exit(1);
}
