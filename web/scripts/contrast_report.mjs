#!/usr/bin/env node
// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Prints the Clarity palette's contrast ratios for the v17 review pairs:
 * text needs 4.5:1, UI boundaries and focus rings 3:1. `--border` is a
 * decorative separator, so its ratio is reported but not enforced.
 *
 *   node scripts/contrast_report.mjs
 */
import fs from "node:fs";
import path from "node:path";

const TEXT = 4.5;
const UI = 3;
const SELECTORS = [':root[data-skin="clarity"]', ':root[data-skin="clarity"].dark'];

const PAIRS = [
  ["--foreground", "--background", TEXT],
  ["--muted-foreground", "--background", TEXT],
  ["--muted-foreground", "--secondary", TEXT],
  ["--muted-foreground", "--muted", TEXT],
  ["--muted-foreground", "--accent", TEXT],
  ["--primary", "--background", TEXT],
  ["--primary", "--secondary", TEXT],
  ["--primary", "--muted", TEXT],
  ["--primary", "--accent", TEXT],
  ["--primary-foreground", "--primary", TEXT],
  ["--destructive", "--background", TEXT],
  ["--destructive-foreground", "--destructive", TEXT],
  ["--success", "--success-surface", UI],
  ["--warning", "--warning-surface", UI],
  ["--info", "--info-surface", UI],
  ["--ring", "--background", UI],
  ["--ring", "--secondary", UI],
  ["--input", "--background", UI],
  ["--input", "--card", UI],
  ["--input", "--popover", UI],
  ["--input", "--secondary", UI],
  ["--input", "--muted", UI],
  ["--input", "--accent", UI],
  ["--border", "--background", null],
];

function parseColor(value) {
  const hex = /^#([0-9a-f]{6})$/i.exec(value.trim());
  if (!hex) throw new Error(`unsupported colour: ${value}`);
  return [0, 2, 4].map((at) => parseInt(hex[1].slice(at, at + 2), 16));
}

function luminance([r, g, b]) {
  const linear = (channel) => {
    const value = channel / 255;
    return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

function palette(css, selector) {
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const block = new RegExp(`${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*\\{([^{}]*)\\}`).exec(clean);
  if (!block) throw new Error(`palette not found: ${selector}`);
  const decls = new Map();
  for (const match of block[1].matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) decls.set(match[1], match[2].trim());
  return decls;
}

const css = fs.readFileSync(path.join(process.cwd(), "app/themes/tokens.css"), "utf8");
let failures = 0;
for (const selector of SELECTORS) {
  const decls = palette(css, selector);
  console.log(`\n${selector}`);
  console.log("pair                                  ratio  min   result");
  for (const [fg, bg, min] of PAIRS) {
    const ratio = contrast(parseColor(decls.get(fg)), parseColor(decls.get(bg)));
    const result = min === null ? "decorative" : ratio >= min ? "pass" : "FAIL";
    if (result === "FAIL") failures += 1;
    console.log(
      `${`${fg} on ${bg}`.padEnd(36)} ${ratio.toFixed(2).padStart(5)}  ${
        min === null ? "  -" : String(min).padStart(4)
      }  ${result}`,
    );
  }
}
if (failures > 0) {
  console.error(`\n${failures} pair(s) below their minimum`);
  process.exitCode = 1;
}
