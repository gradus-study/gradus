import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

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
    "/** Documentation comment. */",
    "function documented() {}",
  ].join("\n");

  assert.deepEqual(commentOnlyLines(source, "fixture.tsx"), [5, 6, 9, 11, 13]);
});

test("TypeScript scanner handles JavaScript and TypeScript file extensions", () => {
  for (const filePath of [
    "fixture.ts",
    "fixture.js",
    "fixture.mjs",
    "fixture.mts",
  ]) {
    assert.deepEqual(
      commentOnlyLines("// note\nconst value = 1;\n", filePath),
      [1],
    );
  }
  for (const filePath of ["fixture.tsx", "fixture.jsx"]) {
    assert.deepEqual(
      commentOnlyLines(
        "const view = <div>\n  {/* note */}\n</div>;\n",
        filePath,
      ),
      [2],
    );
  }
});

test("slashes in a regular expression do not make its source line comment-only", () => {
  const source = "const pattern = /https?:\\/\\/example\\.test/;\n";

  assert.deepEqual(commentOnlyLines(source, "fixture.ts"), []);
});

test("a regular expression on its own line remains executable", () => {
  const source = String.raw`const patterns = [
  /\/*x/
];`;

  assert.deepEqual(commentOnlyLines(source, "fixture.ts"), []);
});

test("JSDoc types and examples remain comment-only", () => {
  const source = [
    "/**",
    " * @param {string} value - Input text.",
    " * @returns {number} The length.",
    " * @example",
    ' * length("text");',
    " */",
    "function length(value) { return value.length; }",
  ].join("\n");

  assert.deepEqual(commentOnlyLines(source, "fixture.js"), [1, 2, 3, 4, 5, 6]);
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

  assert.deepEqual(reportedLines, []);
});

test("a comment inside an asynchronous callback is comment-only", () => {
  const source = [
    "useEffect(() => {",
    "  void prepare(value).then(async () => {",
    "    // Keep the document accessible.",
    "    document.documentElement.lang = value;",
    "  });",
    "}, [value]);",
  ].join("\n");

  assert.deepEqual(commentOnlyLines(source, "fixture.tsx"), [3]);
});

for (const [name, source, extension] of [
  [
    "code after a regular expression containing a slash and star",
    String.raw`const re = /^\/*$/;
const value = 1;
run(value);`,
    "ts",
  ],
  [
    "template text after an interpolation",
    "const text = `${x}\n/* literal text\nstill literal */`;",
    "js",
  ],
  [
    "nested templates",
    "const text = `${`${x}\n/* inner text\nstill text */`}\n// outer text`;",
    "mjs",
  ],
  [
    "code after a regular expression inside JSX",
    String.raw`const view = <div>{s.replace(/\/*/g, '')}
{value}
</div>;`,
    "tsx",
  ],
]) {
  test(`${name} is never reported as comment-only`, () => {
    assert.deepEqual(commentOnlyLines(source, `fixture.${extension}`), []);
  });
}

test("CLI reads NUL-separated file lists and emits an empty object for no sources", () => {
  const directory = mkdtempSync(path.join(tmpdir(), "comment-lines-"));
  try {
    const list = path.join(directory, "changed");
    const output = path.join(directory, "result.json");
    const source = path.join(directory, "new file.tsx");
    writeFileSync(source, "/* note */\nconst view = <div />;\n");
    writeFileSync(list, `${source}\0${path.join(directory, "ignored.md")}\0`);
    const scan = () =>
      execFileSync(process.execPath, [
        fileURLToPath(new URL("./comment_only_lines.mjs", import.meta.url)),
        output,
        "--files-from",
        list,
      ]);
    scan();
    assert.deepEqual(JSON.parse(readFileSync(output, "utf8")), {
      [path.relative(process.cwd(), source)]: [1],
    });

    writeFileSync(list, "");
    scan();
    assert.deepEqual(JSON.parse(readFileSync(output, "utf8")), {});
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
