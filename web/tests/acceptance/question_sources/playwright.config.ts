// MIT-licensed project file (not derived from DeepTutor sources).
// Playwright config that captures review screenshots of /admin/question-sources against a stubbed backend.
// Run from web/:
//   node node_modules/@playwright/test/cli.js test -c tests/acceptance/question_sources/playwright.config.ts
import path from "node:path";
import { defineConfig } from "@playwright/test";
import { CHROME_ENV, CHROME_PATH, TMP_DIR } from "../theme_tokens/support";

process.env.TMPDIR = TMP_DIR;

const HERE = __dirname;
const WEB_DIR = path.resolve(HERE, "..", "..", "..");
const PORT = Number(process.env.QS_SHOTS_PORT ?? 3927);
const ORIGIN = `http://127.0.0.1:${PORT}`;

export default defineConfig({
  testDir: HERE,
  testMatch: ["screens.visual.ts"],
  outputDir: path.join(HERE, ".work", "test-results"),
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  timeout: 240_000,
  use: {
    baseURL: ORIGIN,
    screenshot: "off",
    video: "off",
    launchOptions: { executablePath: CHROME_PATH, env: CHROME_ENV },
  },
  webServer: {
    command: `node node_modules/next/dist/bin/next dev --webpack --hostname 127.0.0.1 --port ${PORT}`,
    cwd: WEB_DIR,
    url: `${ORIGIN}/login`,
    reuseExistingServer: false,
    timeout: 300_000,
    stdout: "pipe",
    stderr: "pipe",
    env: {
      ...process.env,
      TMPDIR: TMP_DIR,
      NEXT_TELEMETRY_DISABLED: "1",
      NEXT_PUBLIC_API_BASE: "http://localhost:8001",
    },
  },
  projects: [{ name: "question-sources", use: { contextOptions: { reducedMotion: "reduce" } } }],
});
