// Modified by the Gradus project, 2026.
import { mkdirSync, readdirSync, rmSync, statSync } from "node:fs";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const webRoot = path.resolve(__dirname, "..");
const distRoot = path.join(webRoot, "dist", "node-tests");
const testRoot = path.join(distRoot, "tests");
const coverageFile = process.env.NODE_TEST_COVERAGE_FILE;

function run(cmd, args) {
  const result = spawnSync(cmd, args, {
    cwd: webRoot,
    stdio: "inherit",
    env: process.env,
  });
  if (result.status !== 0) {
    process.exit(result.status ?? 1);
  }
}

function collectTests(dir) {
  const entries = readdirSync(dir)
    .map((name) => path.join(dir, name))
    .sort((a, b) => a.localeCompare(b));
  const files = [];
  for (const entry of entries) {
    const stats = statSync(entry);
    if (stats.isDirectory()) {
      files.push(...collectTests(entry));
      continue;
    }
    if (entry.endsWith(".test.js")) {
      files.push(entry);
    }
  }
  return files;
}

rmSync(distRoot, { recursive: true, force: true });

const compileArgs = [
  path.join(webRoot, "node_modules", "typescript", "bin", "tsc"),
  "-p",
  "tsconfig.node-tests.json",
];
if (coverageFile) compileArgs.push("--sourceMap", "--inlineSources", "--removeComments");
run(process.execPath, compileArgs);

const testFiles = collectTests(testRoot);
if (testFiles.length === 0) {
  console.error("No compiled node tests found.");
  process.exit(1);
}

// Options for node's test runner, such as a second reporter.
const options = process.argv.slice(2);
if (coverageFile) {
  mkdirSync(path.dirname(coverageFile), { recursive: true });
  // Naming any reporter turns off the default one.
  if (!options.some((option) => option.startsWith("--test-reporter="))) {
    options.push("--test-reporter=spec", "--test-reporter-destination=stdout");
  }
  options.push(
    "--experimental-test-coverage",
    "--test-coverage-exclude=**/tests/**",
    "--test-reporter=lcov",
    `--test-reporter-destination=${coverageFile}.raw`,
  );
}

run(process.execPath, [
  "-r",
  "./scripts/register-node-test-aliases.cjs",
  "--test",
  ...options,
  ...testFiles,
]);

if (coverageFile) {
  run(process.execPath, [
    path.join(webRoot, "scripts", "node-line-coverage.mjs"),
    `${coverageFile}.raw`,
    coverageFile,
  ]);
}
