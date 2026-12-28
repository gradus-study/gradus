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
function runCheck(
  chunkContent: string | null,
  options: {
    rootDestination?: string;
    omitSettingsScript?: boolean;
    missingSettingsChunk?: boolean;
    sharedShell?: boolean;
    requireAuth?: boolean;
  } = {},
) {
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
          if (${Boolean(options.requireAuth)} && request.url !== "/login" &&
              !/^dt_token=[^.]+\\.[^.]+\\.[^.]+$/.test(request.headers.cookie || "")) {
            response.writeHead(307, { Location: "/login" });
            response.end();
            return;
          }
          if (request.url === "/") {
            response.writeHead(307, { Location: ${JSON.stringify(options.rootDestination ?? "/chat")} });
          } else if (request.url === "/login") {
            response.writeHead(200, { "Content-Type": "text/html" });
            response.end(${JSON.stringify(options.sharedShell || options.omitSettingsScript ? '<script src="/_next/static/chunks/fixture.js"></script>' : "<main>login</main>")});
            return;
          } else if (request.url === "/settings" && ${Boolean(options.omitSettingsScript)}) {
            response.writeHead(200, { "Content-Type": "text/html" });
            response.end("<main>settings</main>");
            return;
          } else if (request.url === "/settings" && ${Boolean(options.missingSettingsChunk)}) {
            response.writeHead(200, { "Content-Type": "text/html" });
            response.end('<script src="/_next/static/chunks/missing-settings.js"></script>');
            return;
          } else {
            response.writeHead(200, { "Content-Type": "text/html" });
            response.end(${JSON.stringify(options.omitSettingsScript ? '<script src="/_next/static/chunks/fixture.js"></script>' : options.sharedShell ? '<script src="/_next/static/chunks/fixture.js"></script><script src="/_next/static/chunks/fixture.js"></script>' : '<script src="/_next/static/chunks/fixture.js"></script>')});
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

test("route budget check measures protected pages with a synthetic session cookie", () => {
  const result = runCheck("x", { requireAuth: true });

  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /OK\s+\/chat\s+/);
  assert.match(result.stdout, /OK\s+\/settings\s+/);
  assert.match(result.stdout, /OK\s+root-app-shell\s+/);
});

test("route budget check rejects a checkout without a production build", () => {
  const result = runCheck(null);

  assert.equal(result.status, 1);
  assert.match(result.stderr, /Missing \.next build output/);
});

const chatBudgetKb = Number(
  /route: "\/chat",[^}]*budgetKb: ([\d_]+)/.exec(readFileSync(script, "utf8"))![1].replaceAll("_", ""),
);

test("route budget check rejects an over-budget route and names it", () => {
  const result = runCheck("x".repeat((chatBudgetKb + 1) * 1024));

  assert.equal(result.status, 1);
  assert.match(result.stdout, /FAIL\s+\/chat\s+/);
});

test("route budget check enforces the shared app-shell budget", () => {
  const result = runCheck("x".repeat(400_000), { sharedShell: true });

  assert.equal(result.status, 1);
  assert.match(result.stdout, /FAIL\s+root-app-shell\s+/);
});

test("route budget check enforces the settings route budget", () => {
  const result = runCheck("x".repeat(900_000));

  assert.equal(result.status, 1);
  assert.match(result.stdout, /FAIL\s+\/settings\s+/);
});

test("route budget check rejects a broken home redirect", () => {
  const result = runCheck("x", { rootDestination: "/settings" });

  assert.equal(result.status, 1);
  assert.match(result.stderr, /must redirect to \/chat/);
});

test("route budget check rejects a route with no client chunk instead of measuring it as zero", () => {
  const result = runCheck("x", { omitSettingsScript: true });

  assert.equal(result.status, 1);
  assert.match(result.stderr, /\/settings.*no client chunks/);
});

test("route budget check rejects HTML referencing a missing chunk and names the file", () => {
  const result = runCheck("x", { missingSettingsChunk: true });

  assert.equal(result.status, 1);
  assert.match(result.stderr, /missing client chunk static\/chunks\/missing-settings\.js/);
});
