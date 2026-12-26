// Modified by the Gradus project, 2026.
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

const webRoot = path.dirname(fileURLToPath(import.meta.url));

// jsdom workers are heavy: each one imports React and most of the app graph,
// and this suite is ~320 files. Vitest's default (`cpus - 1` workers) assumes
// every core belongs to this run. On a shared CI runner that becomes a long
// run queue, and a worker can be descheduled for seconds between two polls of
// `waitFor`; the wall-clock cap then expires even though the DOM state the
// test waits for is already correct. Four packed workers keep the queue
// short without leaving cores idle on a larger machine.
const workerCount = Math.max(1, Math.min(4, os.availableParallelism() - 1));

export default defineConfig({
  resolve: {
    alias: {
      "@": webRoot,
    },
  },
  test: {
    coverage: {
      provider: "v8",
      include: ["**/*.{js,jsx,mjs,ts,tsx,mts}"],
      exclude: [
        "**/*.spec.*",
        "**/*.test.*",
        "**/*.generated.*",
        "**/eslint/**",
        "**/tests/**",
        "**/scripts/**",
        "**/probe/**",
        "**/contracts/generated/**",
        "**/contracts/schema/**",
        "**/*.d.ts",
        "**/*.config.*",
      ],
    },
    environment: "jsdom",
    environmentOptions: {
      jsdom: { url: "http://localhost/" },
    },
    setupFiles: ["./tests/setup/rendered.ts"],
    include: ["tests/**/*.spec.ts", "tests/**/*.spec.tsx", "lib/reader/**/*.spec.ts", "features/ui-layout/tm/reader/**/*.spec.tsx"],
    clearMocks: true,
    restoreMocks: true,
    minWorkers: 1,
    maxWorkers: workerCount,
    // Timeouts are a safety net for a hung test, not what decides a pass:
    // every assertion below waits on a DOM or state condition. The values are
    // generous enough that a descheduled worker cannot fail a healthy test.
    testTimeout: 15_000,
    hookTimeout: 15_000,
  },
});
