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

test("the root is the only redirect; old addresses are not forwarded", async () => {
  const rules = await loadRedirects();
  assert.deepEqual(
    rules.map(({ source, destination, permanent }) => ({ source, destination, permanent })),
    [{ source: "/", destination: "/chat", permanent: false }],
  );
});
