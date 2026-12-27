import assert from "node:assert/strict";
import test from "node:test";
import ts from "typescript";
import { excludedLines, mappedLines, readLcov } from "./line-coverage.mjs";

test("only lines that produce JavaScript count, whatever their distance", () => {
  const source = [
    'import type { A } from "./a.js";',
    "// a comment",
    "interface Limit {",
    "  most: number;",
    "}",
    ...Array(40).fill(""),
    "export function twice(value: number) {",
    "  return value * 2;",
    "}",
  ].join("\n");
  const { sourceMapText } = ts.transpileModule(source, {
    compilerOptions: { sourceMap: true, removeComments: true, module: ts.ModuleKind.ESNext },
  });
  assert.deepEqual([...mappedLines(JSON.parse(sourceMapText).mappings)].sort(), [46, 47, 48]);
});

test("hit counts stay with their own file", () => {
  const files = readLcov("SF:src/a.ts\nDA:1,3\nend_of_record\nSF:src/b.ts\nDA:1,0\nend_of_record\n");
  assert.equal(files.get("src/a.ts").get(1), 3);
  assert.equal(files.get("src/b.ts").get(1), 0);
});

test("node coverage ignore markers exclude the requested following lines", () => {
  const source = [
    "/* node:coverage ignore next -- platform fallback */",
    "const first = 1;",
    "/* node:coverage ignore next 2 -- generated adapter */",
    "const second = 2;",
    "const third = 3;",
    "const fourth = 4;",
  ].join("\n");

  assert.deepEqual([...excludedLines(source)].sort((a, b) => a - b), [2, 4, 5]);
});
