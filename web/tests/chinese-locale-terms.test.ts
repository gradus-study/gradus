import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

// Resolve <web>/locales by walking up from the compiled test location
// (dist/node-tests/tests/*.js) until we find the locale catalogs.
function findLocalesRoot(): string {
  let dir = __dirname;
  for (let i = 0; i < 8; i++) {
    const candidate = path.join(dir, "locales");
    if (fs.existsSync(path.join(candidate, "en", "app.json"))) return candidate;
    dir = path.dirname(dir);
  }
  throw new Error("could not locate locales/ directory from " + __dirname);
}

const localesRoot = findLocalesRoot();

type Catalog = Record<string, string>;

function readCatalog(locale: string, namespace: string): Catalog {
  return JSON.parse(
    fs.readFileSync(path.join(localesRoot, locale, namespace), "utf8"),
  ) as Catalog;
}

// Every namespace shipped for both locales. The zh catalog keys on the English
// source copy, so both files share keys and can be compared value for value.
const namespaces = fs
  .readdirSync(path.join(localesRoot, "en"))
  .filter((name) => name.endsWith(".json"))
  .filter((name) => fs.existsSync(path.join(localesRoot, "zh", name)));

// Every locale shows the plain word for the
// course feature. One table, one source of truth, so a locale cannot drift on
// its own.
const FEATURE_NAMES = {
  en: { course: "Course" },
  ja: { course: "コース" },
  zh: { course: "课程" },
} as const;

// The English source text doubles as the i18n key, so the key stays put and
// only the value changes. Both the sentence-case and lower-case source keys
// are in the catalogs.
const FEATURE_KEYS = [
  { key: "Mastery Path", name: "course" },
  { key: "Mastery path", name: "course" },
] as const;

const OLD_ENGLISH_NAMES = [
  "Mastery Path",
  "Course Learning",
] as const;

const ENGLISH_TO_CHINESE = {
  Course: "课程",
} as const;

// Sentences and buttons that name a feature mid-sentence. Kept as a table so
// the check stays data-driven rather than snapshotting whole catalogs.
const USAGE_PINS = [
  { key: "Start a fresh session on this path", chinese: ["课程"] },
  { key: "Questions from chat and mastery paths collect automatically", chinese: ["课程"] },
] as const;

// Retired Chinese feature names. Matching is by whole label, not substring:
// 课程教学 is also ordinary copy ("course teaching"), so 课程教学大纲 must not
// flag while a value that is just the old label must.
const RETIRED_ZH_LABELS = [
  "精通之路",
  "沉浸式观看",
  "沉浸式",
  "深度阅读",
  "课程教学",
] as const;

// The retired feature names must not survive inside a longer sentence either.
// Kept separate from RETIRED_ZH_LABELS because 课程教学 is also ordinary copy,
// so the whole-label check may ignore 课程教学大纲 while this one still guards
// the names that were actually retired.
const RETIRED_ZH_SUBSTRINGS = [
  "沉浸式观看",
  "精通之路",
  "课程教学",
] as const;

const LABEL_DELIMITERS =
  /[\s\u3000，。、；：！？,.;:!?()[\]{}"'“”‘’「」『』《》〈〉—–\-·/|]+/u;

function labelsIn(value: string): Set<string> {
  return new Set(
    value
      .split(LABEL_DELIMITERS)
      .map((token) => token.trim())
      .filter(Boolean),
  );
}

const localeNamespaces = (locale: string): string[] =>
  fs
    .readdirSync(path.join(localesRoot, locale))
    .filter((name) => name.endsWith(".json"));

test("every locale shows the plain feature name for each feature key", () => {
  for (const [locale, names] of Object.entries(FEATURE_NAMES)) {
    const catalog = readCatalog(locale, "app.json");
    for (const { key, name } of FEATURE_KEYS) {
      assert.equal(
        catalog[key],
        names[name],
        `${locale}: ${JSON.stringify(key)} shows ${JSON.stringify(catalog[key])}; expected ${JSON.stringify(names[name])}`,
      );
    }
  }
});

test("no locale keeps an old English feature name in a displayed value", () => {
  for (const locale of Object.keys(FEATURE_NAMES)) {
    for (const namespace of localeNamespaces(locale)) {
      const catalog = readCatalog(locale, namespace);
      for (const [key, value] of Object.entries(catalog)) {
        if (typeof value !== "string") continue;
        for (const old of OLD_ENGLISH_NAMES) {
          assert.equal(
            value.toLowerCase().includes(old.toLowerCase()),
            false,
            `${locale}/${namespace}: ${JSON.stringify(key)} still displays ${JSON.stringify(value)}`,
          );
        }
      }
    }
  }
});

test("zh uses the matching plain label wherever en shows a feature name", () => {
  assert.ok(namespaces.length > 0, "no shared en/zh namespaces found");

  for (const [english, chinese] of Object.entries(ENGLISH_TO_CHINESE)) {
    let matched = 0;
    for (const namespace of namespaces) {
      const en = readCatalog("en", namespace);
      const zh = readCatalog("zh", namespace);
      for (const [key, enValue] of Object.entries(en)) {
        if (enValue !== english) continue;
        matched += 1;
        assert.equal(
          zh[key],
          chinese,
          `${namespace}: ${JSON.stringify(key)} shows ${JSON.stringify(zh[key])} where English shows ${JSON.stringify(enValue)}; expected ${chinese}`,
        );
      }
    }
    assert.ok(matched > 0, `English catalog never uses the label ${english}`);
  }
});

test("zh catalog uses the plain terms inside feature sentences", () => {
  assert.ok(namespaces.length > 0, "no shared en/zh namespaces found");

  for (const pin of USAGE_PINS) {
    let matched = 0;
    for (const namespace of namespaces) {
      const en = readCatalog("en", namespace);
      if (!(pin.key in en)) continue;
      matched += 1;
      const zhValue = readCatalog("zh", namespace)[pin.key];
      assert.equal(
        typeof zhValue,
        "string",
        `${namespace}: ${JSON.stringify(pin.key)} is missing from the zh catalog`,
      );
      for (const term of pin.chinese) {
        assert.ok(
          zhValue.includes(term),
          `${namespace}: ${JSON.stringify(pin.key)} shows ${JSON.stringify(zhValue)}; expected ${term}`,
        );
      }
    }
    assert.ok(matched > 0, `English catalog never contains the key ${JSON.stringify(pin.key)}`);
  }
});

test("retired-label matching ignores compounds that merely contain a word", () => {
  assert.equal(labelsIn("课程教学大纲").has("课程教学"), false);
  assert.equal(labelsIn("课程教学").has("课程教学"), true);
  assert.equal(labelsIn("深度阅读").has("深度阅读"), true);
});

test("zh catalog no longer uses the retired feature labels", () => {
  assert.ok(namespaces.length > 0, "no shared en/zh namespaces found");

  for (const namespace of namespaces) {
    const zh = readCatalog("zh", namespace);
    for (const [key, value] of Object.entries(zh)) {
      if (typeof value !== "string") continue;
      const labels = labelsIn(value);
      for (const retired of RETIRED_ZH_LABELS) {
        assert.equal(
          labels.has(retired),
          false,
          `${namespace}: ${JSON.stringify(key)} still uses ${retired} as a label: ${JSON.stringify(value)}`,
        );
      }
    }
  }
});

test("zh catalog no longer contains a retired feature name anywhere", () => {
  assert.ok(namespaces.length > 0, "no shared en/zh namespaces found");

  for (const namespace of namespaces) {
    const zh = readCatalog("zh", namespace);
    for (const [key, value] of Object.entries(zh)) {
      if (typeof value !== "string") continue;
      for (const retired of RETIRED_ZH_SUBSTRINGS) {
        assert.equal(
          value.includes(retired),
          false,
          `${namespace}: ${JSON.stringify(key)} still contains ${retired}: ${JSON.stringify(value)}`,
        );
      }
    }
  }
});
