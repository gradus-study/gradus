// MIT-licensed project file (not derived from DeepTutor sources).
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { spawnSync } from "node:child_process";
import { test } from "node:test";
import assert from "node:assert/strict";
import path from "node:path";

// The test runner starts in web/.
const script = path.resolve("scripts", "route_budgets.mjs");

/** Runs the check on a made-up build whose pages load one script, or on a checkout that was never built. */
function runCheck(chunkContent: string | null) {
  const root = mkdtempSync(path.join(tmpdir(), "deeptutor-route-budget-"));
  const fixtureWeb = path.join(root, "web");
  const fixtureScript = path.join(fixtureWeb, "scripts", "route_budgets.mjs");
  const nextBin = path.join(fixtureWeb, "node_modules", "next", "dist", "bin", "next");
  try {
    mkdirSync(path.dirname(fixtureScript), { recursive: true });
    mkdirSync(path.dirname(nextBin), { recursive: true });
    writeFileSync(fixtureScript, readFileSync(script));
    if (chunkContent === null) return spawnSync(process.execPath, [fixtureScript], { cwd: fixtureWeb, encoding: "utf8" });
    mkdirSync(path.join(fixtureWeb, ".next", "static", "chunks"), { recursive: true });
    writeFileSync(
      path.join(fixtureWeb, ".next", "build-manifest.json"),
      JSON.stringify({ rootMainFiles: [], polyfillFiles: [] }),
    );
    writeFileSync(path.join(fixtureWeb, ".next", "static", "chunks", "fixture.js"), chunkContent);
    writeFileSync(
      nextBin,
      `
        const http = require("node:http");
        const port = process.argv[process.argv.indexOf("--port") + 1];
        http.createServer((request, response) => {
          if (request.url === "/") {
            response.writeHead(307, { Location: "/chat" });
          } else if (request.url === "/login") {
            response.writeHead(200, { "Content-Type": "text/html" });
            response.end("<main>login</main>");
            return;
          } else {
            response.writeHead(200, { "Content-Type": "text/html" });
            response.end('<script src="/_next/static/chunks/fixture.js"></script>');
            return;
          }
          response.end();
        }).listen(Number(port), "127.0.0.1");
      `,
    );

    return spawnSync(process.execPath, [fixtureScript], {
      cwd: fixtureWeb,
      encoding: "utf8",
    });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

test("route budget check accepts a synthetic build and reports every route", () => {
  const result = runCheck("x");

  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /Route budgets/);
  assert.match(result.stdout, /root-app-shell/);
});

test("route budget check rejects a checkout without a production build", () => {
  const result = runCheck(null);

  assert.equal(result.status, 1);
  assert.match(result.stderr, /Missing \.next build output/);
});

test("route budget check rejects an over-budget route and names it", () => {
  const result = runCheck("x".repeat(1_200_000));

  assert.equal(result.status, 1);
  assert.match(result.stdout, /FAIL\s+\/chat\s+/);
});
