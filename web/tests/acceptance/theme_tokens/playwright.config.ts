// Playwright config for the theme visual specs. Run from web/:
//   node node_modules/@playwright/test/cli.js test -c tests/acceptance/theme_tokens/playwright.config.ts
import path from "node:path";
import { defineConfig } from "@playwright/test";
import {
  BASELINE_DIR,
  CHROME_ENV,
  CHROME_PATH,
  GATE_DIR,
  GATE_ORIGIN,
  GATE_PORT,
  TMP_DIR,
  WORK_DIR,
} from "./support";

// Keep runner temp files on disk, never /tmp.
process.env.TMPDIR = TMP_DIR;

// web/ is three levels up from this folder: web/tests/acceptance/theme_tokens.
const WEB_DIR = path.resolve(GATE_DIR, "..", "..", "..");

export default defineConfig({
  testDir: GATE_DIR,
  testMatch: ["screens.visual.ts", "skin.visual.ts"],
  outputDir: path.join(WORK_DIR, "test-results"),
  fullyParallel: false,
  workers: Number(process.env.THEME_VISUAL_WORKERS ?? 4),
  retries: 0,
  forbidOnly: !!process.env.CI,
  reporter: [["list"]],
  timeout: 240_000,
  expect: {
    timeout: 30_000,
    toHaveScreenshot: {
      // Zero tolerance: any differing pixel fails, including anti-aliasing.
      maxDiffPixels: 0,
      threshold: 0,
      animations: "disabled",
      caret: "hide",
      scale: "css",
    },
  },
  snapshotPathTemplate: `${BASELINE_DIR}/{arg}{ext}`,
  use: {
    baseURL: GATE_ORIGIN,
    trace: "off",
    screenshot: "off",
    video: "off",
    colorScheme: "light",
    launchOptions: {
      executablePath: CHROME_PATH,
      env: CHROME_ENV,
    },
  },
  webServer: {
    // next dev (webpack: Turbopack rejects the node_modules symlink) on a local port only;
    // no real backend is started.
    command: `node node_modules/next/dist/bin/next dev --webpack --hostname 127.0.0.1 --port ${GATE_PORT}`,
    cwd: WEB_DIR,
    url: `${GATE_ORIGIN}/login`,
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
  projects: [
    {
      name: "theme",
      use: { viewport: { width: 1400, height: 900 }, contextOptions: { reducedMotion: "reduce" } },
    },
  ],
});
