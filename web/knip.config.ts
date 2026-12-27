// MIT-licensed project file (not derived from DeepTutor sources).
// Run as `npm run knip`: production files only, so a file that only tests import counts as unused.
// Known problems that are still there are in .knip-suppressions.production.json; the check fails when a
// new one appears or when one listed there is gone.
import { readFileSync } from "node:fs";
import type { KnipConfig } from "knip";
import { parse } from "smol-toml";

interface ListedEntry {
  path: string;
}

// Code that no static import reaches is listed once for every dead-code check; the web/ entries are ours.
const listed = parse(
  readFileSync(new URL("../scripts/checks/entrypoints.toml", import.meta.url), "utf8"),
) as { entry?: ListedEntry[] };
const entries = (listed.entry ?? [])
  .map(({ path }) => path)
  .filter((path) => path.startsWith("web/"))
  .map((path) => `${path.slice("web/".length)}!`);

const config: KnipConfig = {
  workspaces: {
    ".": {
      entry: entries,
      // Tests, the build and test scripts and the local ESLint plugin are not shipped.
      project: ["**/*.{js,mjs,cjs,jsx,ts,tsx,mts,cts}!", "!tests/**!", "!scripts/**!", "!eslint/**!"],
      ignoreDependencies: [
        // The generated CSS in app/themes/fonts/ points at the font files of these packages by url().
        "@fontsource-variable/noto-sans-sc",
        "@fontsource-variable/noto-serif-sc",
      ],
    },
    probe: {
      // Its vite.config.ts needs the probe's own packages, which CI does not install; index.html loads this.
      vite: false,
      entry: ["src/main.ts!"],
      project: ["src/**/*.{ts,vue}!"],
      ignoreDependencies: [
        // core/ and page-view/ import these; the probe bundles them from its own packages (vite.config.ts).
        "pdfjs-dist",
        "remark-directive",
      ],
    },
  },
};

export default config;
