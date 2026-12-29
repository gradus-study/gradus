// Modified by the Gradus project, 2026.
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { expect, it } from "vitest";
import { APP_LANGUAGES } from "../i18n/languages";

const audit = path.resolve("scripts/i18n_audit.mjs");

function runAudit(
  source: string,
  en: Record<string, string>,
  zh = en,
  partial: { ja?: Record<string, string> } = {},
  contextSource = "",
  baseline: string[] = [],
) {
  const root = mkdtempSync(path.join(tmpdir(), "deeptutor-i18n-"));
  try {
    for (const [locale, entries] of Object.entries({
      ...Object.fromEntries(APP_LANGUAGES.map(({ code }) => {
        const entries = { ...en };
        for (const [key, value] of Object.entries(en)) {
          if (!key.endsWith("_other")) continue;
          for (const category of new Intl.PluralRules(code).resolvedOptions().pluralCategories) {
            entries[`${key.slice(0, -6)}_${category}`] ??= value;
          }
        }
        return [code, entries];
      })),
      en,
      zh,
      ...(partial.ja ? { ja: partial.ja } : {}),
    })) {
      mkdirSync(path.join(root, "locales", locale), { recursive: true });
      writeFileSync(path.join(root, "locales", locale, "app.json"), JSON.stringify(entries));
    }
    mkdirSync(path.join(root, "hooks"));
    writeFileSync(path.join(root, "hooks", "sample.ts"), source);
    mkdirSync(path.join(root, "scripts"));
    writeFileSync(
      path.join(root, "scripts", "i18n_unreferenced_keys.txt"),
      baseline.map((key) => `${JSON.stringify(key)}\n`).join(""),
    );
    if (contextSource) {
      mkdirSync(path.join(root, "context"));
      writeFileSync(path.join(root, "context", "sample.tsx"), contextSource);
    }
    return spawnSync(process.execPath, [audit, "--show-missing"], { cwd: root, encoding: "utf8" });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

it("fails for keys absent from both locales, including .ts and conditional calls", () => {
  const result = runAudit('t(active ? "Enabled" : "Disabled"); i18n.t("Missing");', { Enabled: "Enabled" });
  expect(result.status).toBe(1);
  expect(result.stdout).toContain('"Disabled"');
  expect(result.stdout).toContain('"Missing"');
});

it("audits UI literals and translation keys under context/", () => {
  const result = runAudit("", {}, {}, {}, '<button title="Open context">{t("Context key")}</button>');

  expect(result.status).toBe(1);
  expect(result.stdout).toContain("Context key");
  expect(result.stdout).toContain("Open context");
  expect(result.stderr).toContain("1 t() literals lack a locale entry");
});

it("decodes escaped and multiline keys and ignores comments and string contents", () => {
  const source = '// t("Not a call")\nconst example = \'t("Also not a call")\';\nt("Say \\\"hello\\\""); t(`First\nSecond`);';
  const result = runAudit(source, { 'Say "hello"': "Hello", "First\nSecond": "Two lines" });
  expect(result.status, result.stderr + result.stdout).toBe(0);
});

it("accepts complete locale-specific plural forms and rejects incomplete ones", () => {
  const source = 't("Items", { count: 2 });';
  const en = { Items_one: "One item", Items_other: "{{count}} items" };
  const partial = { ja: { Items: "項目" } };
  expect(runAudit(source, en, { Items_other: "{{count}} 项" }, partial).status).toBe(0);
  expect(runAudit(source, { Items_one: "One item" }, { Items_other: "{{count}} 项" }, partial).status).toBe(1);
});

it("requires Japanese entries for every used key", () => {
  const source = 't("One"); t("Two"); t("Three"); t("Four");';
  const en = { One: "One", Two: "Two", Three: "Three", Four: "Four" };
  const result = runAudit(source, en, en, {
    ja: { One: "一", Two: "二", Three: "三" },
  });
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("ja: 1 t() literals lack a locale entry");
});

it("fails on translated placeholder drift in Japanese", () => {
  const source = 't("Hello {{name}}");';
  const en = { "Hello {{name}}": "Hello {{name}}" };
  const result = runAudit(source, en, en, {
    ja: { "Hello {{name}}": "こんにちは {{person}}" },
  });
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("ja: 1 interpolation placeholder mismatches");
});

it("fails on a locale key no code uses unless the baseline lists it", () => {
  const en = { Used: "Used", Orphan: "Orphan" };
  const result = runAudit('t("Used");', en);
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("1 keys no code uses");
  expect(result.stderr).toContain('"Orphan"');
  expect(runAudit('t("Used");', en, en, {}, "", ["Orphan"]).status).toBe(0);
});

it("counts keys spelled out outside t() and keys built from a template head", () => {
  const source = 'const labels = ["Tabled"]; t(labels[0]); t(`status.${name}`);';
  const en = { Tabled: "Tabled", "status.open": "Open" };
  const result = runAudit(source, en);
  expect(result.status, result.stderr + result.stdout).toBe(0);
});

it("fails when a baseline entry is used again or no longer exists", () => {
  const en = { Used: "Used" };
  const result = runAudit('t("Used");', en, en, {}, "", ["Used", "Gone"]);
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("2 entries are now used or gone");
});
