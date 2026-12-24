// MIT-licensed project file (not derived from DeepTutor sources).
//
// Font layer contract: every web font is self-hosted from pinned Fontsource
// packages (SIL OFL), nothing is fetched from Google Fonts, the stacks live in
// tokens.css (Latin face first, PingFang SC first among the Chinese faces, then
// the self-hosted sliced Noto; a punctuation face first in a Chinese UI), the
// generated CJK CSS is current, sliced and leaves emoji to the system font, and
// serif appears only in reader body text.
// Runs with the node tests (cwd = web/).

import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const WEB = process.cwd();
const read = (rel: string): string => fs.readFileSync(path.join(WEB, rel), "utf8");

const FONT_PACKAGES: Record<string, string> = {
  "@fontsource-variable/inter": "Inter Variable",
  "@fontsource-variable/source-serif-4": "Source Serif 4 Variable",
  "@fontsource-variable/noto-sans-sc": "Noto Sans SC Variable",
  "@fontsource-variable/noto-serif-sc": "Noto Serif SC Variable",
};
const GENERATED: Record<string, string> = {
  "@fontsource-variable/noto-sans-sc": "app/themes/fonts/noto-sans-sc.css",
  "@fontsource-variable/noto-serif-sc": "app/themes/fonts/noto-serif-sc.css",
};
const PUNCTUATION_FAMILY: Record<string, string> = {
  "@fontsource-variable/noto-sans-sc": "Gradus CJK Punctuation",
  "@fontsource-variable/noto-serif-sc": "Gradus CJK Punctuation Serif",
};
const PUNCTUATION = [0x2014, 0x2018, 0x2019, 0x201c, 0x201d, 0x2026];

// Same predicate as isStrippedCodePoint() in scripts/build-cjk-font-css.mjs.
const EMOJI_PRESENTATION = /\p{Emoji_Presentation}/u;
const isStrippedCodePoint = (cp: number): boolean =>
  (cp >= 0x1f1e6 && cp <= 0x1f1ff) || EMOJI_PRESENTATION.test(String.fromCodePoint(cp));
// Apple system faces we must not name (PingFang SC is the one allowed exception).
const FORBIDDEN = /-apple-system|BlinkMacSystemFont|SF Pro|SF Mono|New York|Hiragino|Songti|STSong|Heiti|Apple Color Emoji/i;

const tokensCss = (): string => read("app/themes/tokens.css").replace(/\/\*[\s\S]*?\*\//g, "");

/** Raw value of a token's first declaration in tokens.css. */
function tokenValue(name: string): string {
  const m = new RegExp(`${name}\\s*:\\s*([^;]+);`).exec(tokensCss());
  assert.ok(m, `${name} must be defined in tokens.css`);
  return m[1].replace(/\s+/g, " ").trim();
}

/** Family list of a token, with each var(--x, fallback) replaced by its fallback. */
function tokenStack(name: string): string[] {
  return tokenValue(name)
    .replace(/var\(--[\w-]+,\s*([^)]*)\)/g, "$1")
    .split(",")
    .map((f) => f.trim().replace(/^["']|["']$/g, ""));
}

function parseRanges(range: string): Array<[number, number]> {
  return range.split(",").map((token) => {
    const m = /^U\+([0-9a-f]+)(?:-([0-9a-f]+))?$/i.exec(token.trim());
    assert.ok(m, `bad unicode-range token ${token}`);
    const lo = parseInt(m[1], 16);
    return [lo, m[2] ? parseInt(m[2], 16) : lo];
  });
}

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(path.join(WEB, dir), { withFileTypes: true })) {
    const rel = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...sourceFiles(rel));
    else if (/\.(ts|tsx|js|jsx|mjs|cjs|css)$/.test(entry.name)) out.push(rel);
  }
  return out;
}

function fontFaces(css: string): Array<{ family: string; src: string; range: string }> {
  return [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)].map((m) => ({
    family: (/font-family:\s*['"]?([^'";]+)/.exec(m[1]) ?? [])[1] ?? "",
    src: (/url\(([^)]+)\)/.exec(m[1]) ?? [])[1] ?? "",
    range: (/unicode-range:\s*([^;]+)/.exec(m[1]) ?? [])[1] ?? "",
  }));
}

test("no next/font/google and no Google Fonts URL in app sources", () => {
  const files = ["app", "components", "features", "context", "hooks", "lib", "shared"]
    .filter((d) => fs.existsSync(path.join(WEB, d)))
    .flatMap(sourceFiles);
  files.push("tailwind.config.js", "next.config.js", "next.config.mjs", "next.config.ts");
  for (const f of files) {
    if (!fs.existsSync(path.join(WEB, f))) continue;
    const text = read(f);
    assert.doesNotMatch(text, /(from|import|require\()\s*["']next\/font\/google["']/, `${f} imports next/font/google`);
    assert.doesNotMatch(text, /fonts\.(googleapis|gstatic)\.com/, `${f} references Google Fonts`);
  }
});

test("font packages are pinned to exact versions", () => {
  const pkg = JSON.parse(read("package.json"));
  for (const name of Object.keys(FONT_PACKAGES)) {
    const version = pkg.dependencies?.[name];
    assert.ok(version, `${name} must be a dependency`);
    assert.match(version, /^\d+\.\d+\.\d+$/, `${name} must be pinned exactly, got ${version}`);
  }
});

test("layout imports the sans faces; only the reader imports the serif faces", () => {
  const layout = read("app/layout.tsx");
  assert.match(layout, /import "@fontsource-variable\/inter";/);
  assert.match(layout, /import "\.\/themes\/fonts\/noto-sans-sc\.css";/);
  assert.doesNotMatch(layout, /source-serif-4|noto-serif-sc/, "serif @font-face CSS must not ship with the root layout");
  const reader = read("features/ui-layout/tm/reader/ReaderScreen.tsx");
  assert.match(reader, /import "@fontsource-variable\/source-serif-4";/);
  assert.match(reader, /import "@\/app\/themes\/fonts\/noto-serif-sc\.css";/);
});

test("--font-sans: Inter, then PingFang SC, then self-hosted Noto Sans SC", () => {
  assert.match(tokenValue("--font-sans"), /^var\(--font-lead-sans, "Inter Variable"\), "Inter Variable", "PingFang SC", "Noto Sans SC Variable",/);
  const stack = tokenStack("--font-sans");
  assert.equal(stack.at(-1), "sans-serif");
  assert.ok(!stack.some((f) => FORBIDDEN.test(f)), `forbidden face in ${stack.join(", ")}`);
});

test("--font-serif: Source Serif 4, then self-hosted Noto Serif SC", () => {
  assert.match(tokenValue("--font-serif"), /^var\(--font-lead-serif, "Source Serif 4 Variable"\), "Source Serif 4 Variable", "Noto Serif SC Variable",/);
  const stack = tokenStack("--font-serif");
  assert.equal(stack.at(-1), "serif");
  assert.ok(!stack.some((f) => FORBIDDEN.test(f)), `forbidden face in ${stack.join(", ")}`);
});

test("every family in the stacks that we self-host is declared by its package", () => {
  for (const [pkg, family] of Object.entries(FONT_PACKAGES)) {
    const css = GENERATED[pkg] ? read(GENERATED[pkg]) : read(`node_modules/${pkg}/index.css`);
    const families = new Set(fontFaces(css).map((f) => f.family));
    const expected = PUNCTUATION_FAMILY[pkg] ? [family, PUNCTUATION_FAMILY[pkg]] : [family];
    assert.deepEqual([...families], expected, `${pkg} declares ${[...families].join(", ")}`);
  }
});

test("generated CJK font CSS is up to date", () => {
  const r = spawnSync(process.execPath, ["scripts/build-cjk-font-css.mjs", "--check"], { cwd: WEB, encoding: "utf8" });
  assert.equal(r.status, 0, r.stderr);
});

test("CJK fonts are sliced, resolvable, and leave emoji to the system font", () => {
  for (const [pkg, rel] of Object.entries(GENERATED)) {
    const faces = fontFaces(read(rel));
    const slices = faces.filter((f) => f.family !== PUNCTUATION_FAMILY[pkg]);
    assert.ok(slices.length >= 50, `${rel}: expected unicode-range slices, got ${slices.length}`);
    const covered = (cp: number) => slices.some((f) => parseRanges(f.range).some(([lo, hi]) => cp >= lo && cp <= hi));
    for (const face of faces) {
      assert.ok(face.src.startsWith(`../../../node_modules/${pkg}/files/`) && face.src.endsWith(".woff2"), `${rel}: src ${face.src}`);
      const file = path.resolve(WEB, path.dirname(rel), face.src);
      assert.ok(fs.existsSync(file), `${face.src} must exist`);
      assert.ok(fs.statSync(file).size < 200_000, `${face.src} is not a small slice`);
      for (const [lo, hi] of parseRanges(face.range)) {
        for (let cp = lo; cp <= hi; cp++) {
          assert.ok(!isStrippedCodePoint(cp), `${rel}: U+${cp.toString(16)} is an emoji code point`);
        }
      }
    }
    // Text-style symbols stay with Noto: ★ ✓ ❶ ♪ ⬅.
    for (const cp of [0x2605, 0x2713, 0x2776, 0x266a, 0x2b05]) {
      assert.ok(covered(cp), `${rel}: U+${cp.toString(16)} should stay covered`);
    }
  }
});

test("Chinese UI puts a punctuation-only face before the Latin face", () => {
  const zh = /:root:lang\(zh\)\s*\{([^}]*)\}/.exec(tokensCss());
  assert.ok(zh, "tokens.css must have a :root:lang(zh) block");
  assert.match(zh[1], /--font-lead-sans:\s*"Gradus CJK Punctuation";/);
  assert.match(zh[1], /--font-lead-serif:\s*"Gradus CJK Punctuation Serif";/);
  for (const [pkg, rel] of Object.entries(GENERATED)) {
    const css = read(rel);
    const faces = [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)]
      .map((m) => m[1])
      .filter((body) => body.includes(`'${PUNCTUATION_FAMILY[pkg]}'`));
    assert.ok(faces.length > 0, `${rel}: no punctuation face`);
    const cps = new Set<number>();
    for (const body of faces) {
      const range = (/unicode-range:\s*([^;]+)/.exec(body) ?? [])[1] ?? "";
      for (const [lo, hi] of parseRanges(range)) for (let cp = lo; cp <= hi; cp++) cps.add(cp);
      if (pkg.endsWith("noto-sans-sc")) assert.match(body, /src:\s*local\("PingFang SC/, "sans punctuation tries PingFang first");
    }
    assert.deepEqual([...cps].sort((a, b) => a - b), PUNCTUATION, `${rel}: punctuation face covers only the punctuation`);
  }
});

// The UI is sans; serif is only for reader body text. Serif may appear
// only in these exact places (file -> trimmed source line), besides the token and
// @font-face definitions under app/themes/:
const SERIF_EXCEPTIONS: Record<string, string> = {};
const SERIF_ANYWHERE = /\bfont-serif\b|--font-serif|fontFamily\.serif|\bui-serif\b|\bGeorgia\b/;
// The generic family as a font-list item ("…, serif"), not prose such as t("Use serif font").
const BARE_SERIF = /(?:^|,)\s*serif\s*(?:,|$)/;
const BARE_SERIF_CSS = /(?<![-\w])serif\s*[,;]/;

function stripComments(text: string, css: boolean): string {
  const noBlocks = text.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "));
  return css ? noBlocks : noBlocks.replace(/(^|[^:"'`])\/\/.*$/gm, "$1");
}

/** Lines that use serif: for CSS any mention, for scripts only inside string literals. */
function serifLines(rel: string): string[] {
  const css = rel.endsWith(".css");
  const lines = stripComments(read(rel), css).split("\n");
  return lines
    .map((line) => line.trim())
    .filter((line) => {
      if (SERIF_ANYWHERE.test(line)) return true;
      if (css) return BARE_SERIF_CSS.test(line);
      return [...line.matchAll(/(["'`])((?:\\.|(?!\1).)*)\1/g)].some((m) => BARE_SERIF.test(m[2]));
    });
}

test("serif is used only for reader body text", () => {
  const files = ["app", "components", "features", "context", "hooks", "lib", "shared", "i18n"]
    .filter((d) => fs.existsSync(path.join(WEB, d)))
    .flatMap(sourceFiles)
    .map((f) => f.split(path.sep).join("/"))
    .filter((f) => !f.startsWith("app/themes/"));
  const offenders: string[] = [];
  for (const f of files) {
    const allowed = SERIF_EXCEPTIONS[f];
    const hits = serifLines(f);
    if (allowed) {
      assert.deepEqual(hits, [allowed], `${f}: serif only in the recorded exception`);
    } else if (hits.length) {
      offenders.push(...hits.map((h) => `${f}: ${h}`));
    }
  }
  assert.deepEqual(offenders, [], "UI sources must use the sans font");
  const globals = read("app/globals.css");
  const prose = /\.prose\s*\{([^}]*)\}/.exec(globals);
  assert.ok(prose, ".prose rule must exist");
  assert.doesNotMatch(prose[1], /font-(serif|sans)|font-family/, ".prose must inherit its font");
  assert.doesNotMatch(globals, /\.prose h[1-6][^{]*\{[^}]*font-(serif|sans)/, ".prose headings must inherit their font");
});
