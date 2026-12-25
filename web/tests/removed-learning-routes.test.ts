// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Learning conversations are a mode of the one chat page. Their old routes,
 * /learning/mastery/new[/<id>] and /learning/mastery/<path>/sessions[/<id>], are deleted with no
 * compatibility entry and no redirect. Nothing may link to them again: not the web app, not the
 * Next config, not the backend that builds links. Run from web/.
 */
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const webRoot = process.cwd();
const repoRoot = path.resolve(webRoot, "..");

const REMOVED: Array<[string, RegExp]> = [
  ["/learning/mastery/new", /\/learning\/mastery\/new\b/],
  ["/learning/mastery/<path>/sessions", /\/learning\/mastery\/(?:\$\{[^}]+\}|:[A-Za-z]+|[A-Za-z0-9_%.-]+)\/sessions\b/],
  ["the mastery sessions route directory", /mastery\/\[pathId\]\/sessions/],
  ["a removed route builder", /\b(?:masterySessionsRoute|unfiledMasteryRoute|UNFILED_MASTERY_HOME|existingMasterySessionRoute)\b/],
];

const WEB_DIRS = ["app", "components", "context", "contracts", "core", "features", "hooks", "lib", "shared", "scripts", "tests/e2e"];
const WEB_FILES = ["next.config.js", "proxy.ts"];
const BACKEND_DIRS = ["deeptutor"];

function* files(dir: string, extensions: RegExp): Generator<string> {
  if (!existsSync(dir)) return;
  for (const entry of readdirSync(dir)) {
    if (entry === "node_modules" || entry.startsWith(".")) continue;
    const full = path.join(dir, entry);
    if (statSync(full).isDirectory()) yield* files(full, extensions);
    else if (extensions.test(entry)) yield full;
  }
}

function offenders(paths: Iterable<string>): string[] {
  const found: string[] = [];
  for (const file of paths) {
    const text = readFileSync(file, "utf8");
    for (const [label, pattern] of REMOVED) {
      if (pattern.test(text)) found.push(`${path.relative(repoRoot, file)}: ${label}`);
    }
  }
  return found;
}

test("the learning conversation routes are deleted", () => {
  const mastery = path.join(webRoot, "app/(workspace)/learning/mastery");
  assert.ok(!existsSync(path.join(mastery, "new")));
  assert.ok(!existsSync(path.join(mastery, "[pathId]/sessions")));
  // The learning overviews that are not conversations stay.
  assert.ok(existsSync(path.join(mastery, "page.tsx")));
  assert.ok(existsSync(path.join(mastery, "[pathId]/page.tsx")));
});

test("no web code links to the removed routes", () => {
  const web = [
    ...WEB_DIRS.flatMap((dir) => [...files(path.join(webRoot, dir), /\.(?:[cm]?[jt]sx?|json)$/)]),
    ...WEB_FILES.map((file) => path.join(webRoot, file)).filter(existsSync),
  ];
  assert.deepEqual(offenders(web), []);
});

test("no backend code builds links to the removed routes", () => {
  const backend = BACKEND_DIRS.flatMap((dir) => [...files(path.join(repoRoot, dir), /\.(?:py|json|ya?ml)$/)]);
  assert.deepEqual(offenders(backend), []);
});

test("the Next config redirects nothing into the removed routes", async () => {
  const config = (await import(path.join(webRoot, "next.config.js"))) as {
    default?: { redirects?: () => Promise<Array<{ destination: string }>> };
    redirects?: () => Promise<Array<{ destination: string }>>;
  };
  const redirects = config.redirects ?? config.default?.redirects;
  assert.equal(typeof redirects, "function");
  for (const entry of await redirects!()) {
    for (const [label, pattern] of REMOVED) {
      assert.ok(!pattern.test(entry.destination), `${entry.destination} leads to ${label}`);
    }
  }
});
