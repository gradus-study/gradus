// MIT-licensed project file (not derived from DeepTutor sources).
// probe/ shows that an interface needs nothing but core/ and page-view/. dependency-cruiser cannot read .vue
// files here, as their compiler is not a package of this project.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const web = process.cwd();
const probe = path.join(web, "probe");
const others = [
  "app", "components", "context", "contracts", "core", "features", "hooks", "lib", "page-view", "shared",
];
const IMPORT = /\b(?:from|import)\s*\(?\s*["'`]([^"'`\s<>]+)["'`]/g;

function files(directory: string): string[] {
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    if (["node_modules", "dist"].includes(entry.name)) return [];
    const target = path.join(directory, entry.name);
    if (entry.isDirectory()) return files(target);
    return /\.(?:vue|[cm]?[jt]sx?)$/.test(entry.name) ? [target] : [];
  });
}
const importsOf = (source: string) => [...source.matchAll(IMPORT)].map(([, name]) => name);

const manifest = JSON.parse(fs.readFileSync(path.join(probe, "package.json"), "utf8"));
const packages = Object.keys({ ...manifest.dependencies, ...manifest.devDependencies });

/** Whether a file of probe/ may import this. */
function isAllowed(file: string, name: string): boolean {
  if (name.startsWith(".")) {
    const target = path.relative(web, path.resolve(path.dirname(file), name));
    return /^(?:probe|core|page-view)\//.test(target);
  }
  return name.startsWith("node:")
    || packages.some((own) => name === own || name.startsWith(`${own}/`));
}

test("probe/ imports only core/, page-view/, itself and its own packages", () => {
  const all = files(probe).flatMap((file) => importsOf(fs.readFileSync(file, "utf8"))
    .map((name) => ({ file, name })));
  assert.ok(all.some(({ name }) => name.includes("core/turn/chat")), "found the imports");
  assert.deepEqual(all.filter(({ file, name }) => !isAllowed(file, name)), []);
  // What it refuses.
  const page = path.join(probe, "src/App.vue");
  for (const name of ["react", "@/core/store", "../../lib/latex", "../../contracts/parse", "vuex"]) {
    assert.equal(isAllowed(page, name), false, name);
  }
});

test("nothing else imports probe/", () => {
  const found = others.flatMap((root) => files(path.join(web, root))).filter((file) =>
    importsOf(fs.readFileSync(file, "utf8")).some((name) => name.startsWith("@/probe/")
      || (name.startsWith(".")
        && path.resolve(path.dirname(file), name).startsWith(`${probe}${path.sep}`))));
  assert.deepEqual(found, []);
});
