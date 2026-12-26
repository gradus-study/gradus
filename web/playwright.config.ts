// Modified by the Gradus project, 2026.
import { defineConfig, devices } from "@playwright/test";

const BASE_URL =
  process.env.WEB_BASE_URL ||
  process.env.NEXT_PUBLIC_API_BASE ||
  "http://localhost:3000";
/** The session that sign-in.setup.ts leaves for the tests after it. */
export const SIGNED_IN_STATE = "test-results/.signed-in.json";
/** What a test needs to start signed in. clean_artifacts.py takes the session out of a trace before it is published. */
const SIGNED_IN = {
  storageState: SIGNED_IN_STATE,
  trace: "retain-on-failure",
  screenshot: "only-on-failure",
} as const;
const SERIAL_MODE = process.env.PW_SERIAL === "1";

export default defineConfig({
  testDir: "./tests",
  fullyParallel: !SERIAL_MODE,
  forbidOnly: !!process.env.CI,
  // One retry at most, and the CI summary names every test that needed it.
  retries: process.env.CI ? 1 : 0,
  workers: SERIAL_MODE ? 1 : undefined,
  reporter: [["html", { open: "never" }], ["list"]],
  use: {
    baseURL: BASE_URL,
    trace: "on-first-retry",
    // For a machine whose Chromium is not the build Playwright downloads.
    launchOptions: process.env.PW_CHROMIUM_PATH
      ? { executablePath: process.env.PW_CHROMIUM_PATH }
      : {},
  },
  projects: [
    {
      name: "ui-audit",
      testMatch: "**/*.audit.ts",
      testIgnore: "**/e2e/turn-lifecycle.audit.ts",
      use: { ...devices["Desktop Chrome"] },
    },
    // Down to mobile-keyboard-webkit: these need the whole app, see .github/scripts/browser-tests.sh.
    {
      name: "sign-in",
      testMatch: "**/e2e/sign-in.setup.ts",
      timeout: 60_000,
      expect: { timeout: 20_000 },
      // The password is typed on the page being recorded.
      use: { ...devices["Desktop Chrome"], trace: "off", screenshot: "off" },
    },
    {
      name: "critical-turns",
      testMatch: "**/e2e/turn-lifecycle.audit.ts",
      dependencies: ["sign-in"],
      // Long enough for a busy CI machine; every check waits for a state, not for the time to pass.
      timeout: 60_000,
      expect: { timeout: 20_000 },
      use: { ...devices["Desktop Chrome"], ...SIGNED_IN },
    },
    {
      name: "signed-in-pages",
      testMatch: [
        "**/e2e/compliance-and-ux.audit.ts",
        "**/e2e/mobile-keyboard.audit.ts",
        "**/e2e/release-ui-matrix.audit.ts",
      ],
      dependencies: ["sign-in"],
      use: { ...devices["Desktop Chrome"], ...SIGNED_IN },
    },
    {
      name: "mobile-keyboard-webkit",
      testMatch: "**/e2e/mobile-keyboard.audit.ts",
      dependencies: ["sign-in"],
      use: { ...devices["iPhone 13"], ...SIGNED_IN },
    },
  ],
});
