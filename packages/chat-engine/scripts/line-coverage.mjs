/**
 * Reduce Node's LCOV report to the TypeScript lines that produce JavaScript.
 *
 * Node counts every physical line, so an edited interface or type import would read as untested
 * code, and it leaves out files that no test loads. The compiler's source maps say which lines
 * run; the files nobody loaded are added with a count of 0.
 *
 * Usage: node scripts/line-coverage.mjs <node.lcov> <result.lcov>, after a build with
 * --removeComments, since the maps also list comments that the compiler keeps.
 */
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const DIGITS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

/** The 1-based source lines that a source map's `mappings` string refers to. */
export function mappedLines(mappings) {
  const lines = new Set();
  let source = 0;
  for (const segment of mappings.split(/[;,]/)) {
    const fields = [];
    let value = 0;
    let shift = 0;
    for (const character of segment) {
      const digit = DIGITS.indexOf(character);
      value += (digit & 31) << shift;
      shift += 5;
      if (digit & 32) continue;
      fields.push(value & 1 ? -(value >> 1) : value >> 1);
      value = 0;
      shift = 0;
    }
    if (fields.length < 4) continue;
    source += fields[2];
    lines.add(source + 1);
  }
  return lines;
}

/** Hit counts per file and line. */
export function readLcov(text) {
  const files = new Map();
  let lines;
  for (const row of text.split("\n")) {
    if (row.startsWith("SF:")) files.set(row.slice(3).trim(), (lines = new Map()));
    else if (row.startsWith("DA:")) {
      const [line, count] = row.slice(3).split(",").map(Number);
      lines.set(line, count);
    }
  }
  return files;
}

/** Source lines excluded by Node's explicit ignore-next coverage comments. */
export function excludedLines(source) {
  const excluded = new Set();
  const marker = /\/\*\s*node:coverage\s+ignore\s+next(?:\s+(\d+))?(?:\s+--[^\*]*)?\s*\*\//i;
  for (const [index, line] of source.split("\n").entries()) {
    const match = line.match(marker);
    if (!match) continue;
    const count = Number(match[1] ?? 1);
    for (let offset = 1; offset <= count; offset += 1) excluded.add(index + 1 + offset);
  }
  return excluded;
}

function main(input, output) {
  const measured = readLcov(readFileSync(input, "utf8"));
  const rows = [];
  for (const name of readdirSync("src", { recursive: true }).sort()) {
    if (!name.endsWith(".ts") || name.endsWith(".d.ts")) continue;
    const file = join("src", name);
    const map = JSON.parse(readFileSync(join("dist", file.replace(/\.ts$/, ".js.map")), "utf8"));
    const counts = measured.get(file);
    const excluded = excludedLines(readFileSync(file, "utf8"));
    rows.push(`SF:${file}`);
    for (const line of [...mappedLines(map.mappings)]
      .filter((sourceLine) => !excluded.has(sourceLine))
      .sort((a, b) => a - b)) {
      rows.push(`DA:${line},${counts?.get(line) ?? 0}`);
    }
    rows.push("end_of_record");
  }
  writeFileSync(output, `${rows.join("\n")}\n`);
}

if (process.argv[1]?.endsWith("line-coverage.mjs")) main(process.argv[2], process.argv[3]);
