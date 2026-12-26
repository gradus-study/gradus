// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";

interface RedirectRule {
  source: string;
  destination: string;
  permanent?: boolean;
  statusCode?: number;
}

async function loadRedirects(): Promise<RedirectRule[]> {
  const nodeRequire = createRequire(path.join(process.cwd(), "package.json"));
  const config = nodeRequire("./next.config.js") as {
    redirects?: () => Promise<RedirectRule[]>;
  };
  assert.equal(typeof config.redirects, "function");
  return config.redirects!();
}

test("root redirects to /chat and legacy books/mastery paths redirect under /learning", async () => {
  const rules = await loadRedirects();
  assert.ok(
    rules.some(
      (rule) =>
        rule.source === "/" &&
        rule.destination === "/chat" &&
        rule.permanent === false,
    ),
    "expected / -> /chat temporary redirect",
  );
  for (const surface of ["books", "mastery"]) {
    assert.ok(
      rules.some(
        (rule) =>
          rule.source === `/${surface}/:path*` &&
          rule.destination === `/learning/${surface}/:path*` &&
          rule.statusCode === 301,
      ),
      `expected /${surface}/:path* -> /learning/${surface}/:path* 301 redirect`,
    );
  }
});

test("no Next redirect targets removed learning conversation routes", async () => {
  const rules = await loadRedirects();
  const retired = [
    /\/learning\/mastery\/new\b/,
    /\/learning\/mastery\/[^/]+\/sessions\b/,
  ];
  for (const rule of rules) {
    for (const pattern of retired) {
      assert.doesNotMatch(
        rule.destination,
        pattern,
        `redirect destination ${rule.destination} targets a removed route`,
      );
    }
  }
});
