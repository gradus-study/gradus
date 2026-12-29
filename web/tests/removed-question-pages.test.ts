// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const web = process.cwd();
const removed = [
  "/learning/practice",
  "/space/questions",
  "/admin/question-sources",
  "/calendar",
  "/kanban",
];

function pageDirs(dir: string, route = ""): string[] {
  const found: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = path.join(dir, name);
    if (!statSync(full).isDirectory()) continue;
    // Route groups such as (workspace) add nothing to the address.
    const next = /^\(.*\)$/.test(name) ? route : `${route}/${name}`;
    if (existsSync(path.join(full, "page.tsx"))) found.push(next);
    found.push(...pageDirs(full, next));
  }
  return found;
}

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) return sources(full);
    return /\.(ts|tsx)$/.test(name) ? [full] : [];
  });
}

test("removed practice, question-bank, calendar and task-board pages are gone", () => {
  const pages = pageDirs(path.join(web, "app"));
  for (const route of removed) assert.ok(!pages.includes(route), `${route} is still a page`);
});

test("nothing in the app links to the removed pages", () => {
  const roots = ["app", "components", "features", "lib", "core", "context", "hooks"]
    .map((dir) => path.join(web, dir))
    .filter((dir) => existsSync(dir));
  for (const file of roots.flatMap(sources)) {
    const text = readFileSync(file, "utf8");
    for (const route of removed) {
      assert.ok(!text.includes(route), `${path.relative(web, file)} still mentions ${route}`);
    }
  }
});
