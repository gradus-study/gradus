// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (relative: string) =>
  fs.readFileSync(path.resolve(process.cwd(), relative), "utf8");

test("settings layout installs independently memoized provider slices", () => {
  const layout = read("app/(settings)/settings/layout.tsx");
  for (const provider of [
    "UiSettingsProvider",
    "ModelCatalogProvider",
  ]) {
    assert.match(layout, new RegExp(`<${provider}>`));
  }

  const ui = read("features/settings/store/UiSettingsProvider.tsx");
  const catalog = read("features/settings/store/ModelCatalogProvider.tsx");
  for (const source of [ui, catalog]) {
    assert.match(source, /useMemo/);
    assert.doesNotMatch(source, /\}, \[source\]\)/);
  }
});

test("appearance consumes only the UI preference slice", () => {
  const appearance = read(
    "features/settings/sections/AppearanceSettingsSection.tsx",
  );
  assert.match(appearance, /useUiSettings\(\)/);
  assert.doesNotMatch(appearance, /useSettings\(\)/);
});

test("settings mounts one feature section on demand, never route modules", () => {
  const page = read("components/settings/SettingsPageContent.tsx");
  assert.match(page, /dynamic\(/);
  assert.match(page, /<TabPage key=\{route\.tab\}/);
  assert.doesNotMatch(page, /CategoryScroll/);
  const registry = read("components/settings/upstream-pages.tsx");
  assert.match(registry, /dynamic\(/);
  assert.match(registry, /<Component key=\{pageKey\}/);
});
