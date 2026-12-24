// MIT-licensed project file (not derived from DeepTutor sources).
//
// Secondary text must use --muted-foreground as it is. The token is tuned to
// 4.5:1 on every surface (contrast.test.ts); an alpha on top (Tailwind `/70`,
// color-mix with transparent) drops it below WCAG AA, e.g. /80 on white under
// Clarity is about 3.7:1. `/0` (fully hidden until hover) is not text on screen
// and stays allowed. Runs with the node tests (cwd = web/).

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const ROOTS = ["app", "components", "features", "lib", "shared", "hooks", "context"];
const BANNED: RegExp[] = [
  /\btext-(?:\[var\(--muted-foreground\)\]|muted-foreground)\/(?!0\b)\d+/g,
  /\btext-\[color-mix\(in_srgb,var\(--muted-foreground\)_\d+%/g,
  /\bcolor:\s*color-mix\(in srgb,\s*var\(--muted-foreground\)\s+\d+%/g,
];

function sources(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...sources(full));
    else if (/\.(tsx?|css)$/.test(entry.name)) out.push(full);
  }
  return out;
}

test("no alpha on --muted-foreground text", () => {
  const hits: string[] = [];
  for (const root of ROOTS) {
    const abs = path.join(process.cwd(), root);
    if (!fs.existsSync(abs)) continue;
    for (const file of sources(abs)) {
      const text = fs.readFileSync(file, "utf8");
      text.split("\n").forEach((line, i) => {
        for (const re of BANNED) {
          for (const m of line.matchAll(re)) {
            hits.push(`${path.relative(process.cwd(), file)}:${i + 1} ${m[0]}`);
          }
        }
      });
    }
  }
  assert.deepEqual(hits, [], `use text-[var(--muted-foreground)] without alpha:\n${hits.join("\n")}`);
});
