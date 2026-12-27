import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";

import { commentOnlyLines } from "./comment_only_lines.mjs";

test("TypeScript scanner excludes comment-only lines without mistaking source text for comments", () => {
  const source = [
    'const text = "// string";',
    'const blockText = "/* not a comment */";',
    "const template = `/* template */`;",
    "const templateSlash = `// template text`;",
    "/* a block comment",
    "   spanning lines */",
    "const value = 1; // code shares this line",
    "const view = (<div>",
    "  {/* JSX comment */}",
    "</div>);",
    "  // ordinary comment",
    "const next = 2;",
  ].join("\n");

  assert.deepEqual(
    commentOnlyLines(source, "fixture.tsx"),
    [5, 6, 9, 11],
  );
});

test("TypeScript scanner handles JavaScript and TypeScript file extensions", () => {
  for (const filePath of ["fixture.ts", "fixture.js", "fixture.mjs"]) {
    assert.deepEqual(commentOnlyLines("// note\nconst value = 1;\n", filePath), [1]);
  }
  for (const filePath of ["fixture.tsx", "fixture.jsx"]) {
    assert.deepEqual(
      commentOnlyLines("const view = <div>\n  {/* note */}\n</div>;\n", filePath),
      [2],
    );
  }
});

test("slashes in a regular expression do not make its source line comment-only", () => {
  const source = "const pattern = /https?:\\/\\/example\\.test/;\n";

  assert.deepEqual(commentOnlyLines(source, "fixture.ts"), []);
});

test("JSX text that looks like a line comment remains executable content", () => {
  const source = [
    "const view = (",
    "  <div>",
    "    // this is rendered text",
    "    {/* this is a comment */}",
    "  </div>",
    ");",
  ].join("\n");

  assert.deepEqual(commentOnlyLines(source, "fixture.tsx"), [4]);
});

test("a changed code line remains executable even when it contains a comment", () => {
  const source = "const value = 1; // comment\n";

  assert.deepEqual(commentOnlyLines(source, "fixture.ts"), []);
});

test("a real code line is never reported as comment-only", () => {
  const source = "if (enabled) {\n  run();\n}\n";
  const reportedLines = commentOnlyLines(source, "fixture.ts");

  assert.ok(!reportedLines.includes(2));
});

test("the real I18nProvider accessibility comment is a comment-only line", () => {
  const source = readFileSync("i18n/I18nProvider.tsx", "utf8");
  const targetLine = source
    .split("\n")
    .findIndex((line) => line.includes("Keep <html lang=")) + 1;

  assert.ok(targetLine > 0, "the changed accessibility comment must exist");
  assert.ok(commentOnlyLines(source, "i18n/I18nProvider.tsx").includes(targetLine));
});
