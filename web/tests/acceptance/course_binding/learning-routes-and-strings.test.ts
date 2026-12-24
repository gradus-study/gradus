// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Regression of the existing mastery routes, and the fixed zh strings.
 *
 * The course page /learning/mastery/[pathId] still exists.
 * Learning conversations are a mode of the chat page, so the path's sessions routes and the no-path entry route
 * are removed and must stay removed. The no-path entry's zh label is still fixed here.
 * The zh locale carries the course strings. The keys are
 * English originals, so the check reads the zh values of locales/zh/app.json and common.json. Run from web/.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const webRoot = process.cwd();
const learning = path.join(webRoot, "app/(workspace)/learning/mastery");

test("the course page stays; the learning conversation routes are gone", () => {
  assert.ok(existsSync(path.join(learning, "[pathId]/page.tsx")), "missing the course page");
  for (const dir of ["[pathId]/sessions", "new"]) {
    assert.ok(!existsSync(path.join(learning, dir)), `removed route came back: ${dir}`);
  }
});

function zhValues(): string[] {
  const values: string[] = [];
  for (const file of ["app.json", "common.json"]) {
    const data = JSON.parse(readFileSync(path.join(webRoot, "locales/zh", file), "utf8")) as Record<string, unknown>;
    for (const value of Object.values(data)) {
      if (typeof value === "string") values.push(value);
    }
  }
  return values;
}

test("the learning home carries the 新学习对话 entry label in zh", () => {
  assert.ok(zhValues().includes("新学习对话"), "zh locale lacks the 新学习对话 label");
});

test("header and binding strings exist in zh", () => {
  const values = zhValues();
  const exact = [
    "未归入课程 · 选择",
    "都不是 / 新建课程",
    "不归入课程",
    "建议新建课程",
    "进入大纲模式",
  ];
  for (const text of exact) {
    assert.ok(values.includes(text), `zh locale lacks exact value ${text}`);
  }
  const templates: Array<[string, RegExp]> = [
    ["已归入《…》 · 点此更改", /^已归入《.+》 · 点此更改$/],
    ["这个问题似乎属于《…》，切换？", /^这个问题似乎属于《.+》，切换？$/],
    ["把这条学习路径升级为课程《…》？", /^把这条学习路径升级为课程《.+》？$/],
  ];
  for (const [label, pattern] of templates) {
    assert.ok(
      values.some((value) => pattern.test(value)),
      `zh locale lacks a value shaped like ${label}`,
    );
  }
});
