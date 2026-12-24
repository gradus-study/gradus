// MIT-licensed project file (not derived from DeepTutor sources).
//
// Removing the opening starter suggestions is a cross-cutting deletion: a
// component, a settings page, navigation entries, API clients and localized
// copy all used to agree with each other. This guard keeps any one of them
// from quietly coming back without the rest.

import fs from "node:fs";
import path from "node:path";
import { expect, it } from "vitest";

const WEB = process.cwd();

function read(relative: string): string {
  return fs.readFileSync(path.join(WEB, relative), "utf8");
}

function exists(relative: string): boolean {
  return fs.existsSync(path.join(WEB, relative));
}

it("removes the starter components and their chat-home render", () => {
  expect(exists("components/chat/home/StarterSuggestions.tsx")).toBe(false);
  expect(exists("components/chat/home/StarterIcons.ts")).toBe(false);

  const workspace = read("features/chat/components/ChatWorkspace.tsx");
  expect(workspace).not.toContain("StarterSuggestions");
  expect(workspace).not.toContain("/api/dashboard/suggestions");
});

it("removes the starter settings page and every navigation registration", () => {
  expect(exists("features/settings/sections/StartersSettingsSection.tsx")).toBe(
    false,
  );

  for (const file of [
    "features/settings/navigation/settings-nav.ts",
    "features/settings/navigation/settings-pages.ts",
    "features/settings/navigation/settings-tabs.ts",
    "features/admin/navigation/admin-pages.ts",
    "components/settings/upstream-pages.tsx",
    "lib/settings-extensions.ts",
    "components/settings/TaskModelsWorkspace.tsx",
  ]) {
    expect(read(file), file).not.toMatch(/\bstarters\b|chat-starters/);
  }
});

it("drops starter prompts from page customization", () => {
  const customization = read("lib/page-customization.ts");
  expect(customization).not.toMatch(/STARTER_GROUPS|StarterPrompt|starterPrompts/);
  expect(customization).not.toContain("starters:");
});

it("removes starter copy from every app locale", () => {
  const locales = path.join(WEB, "locales");
  const offenders: string[] = [];
  for (const locale of fs.readdirSync(locales)) {
    for (const name of ["app.json", "common.json"]) {
      const file = path.join(locales, locale, name);
      if (!fs.existsSync(file)) continue;
      const entries = JSON.parse(fs.readFileSync(file, "utf8")) as Record<
        string,
        string
      >;
      for (const key of Object.keys(entries)) {
        if (
          key.startsWith("starters.") ||
          key === "Start points" ||
          key === "Starting points" ||
          key === "Recent activities" ||
          key.startsWith("More gives the model a longer view") ||
          key === "Loading starter settings..." ||
          key === "Suggest what to explore next" ||
          key === "Finding what to explore next..." ||
          key === "Not enough history yet — have a conversation first." ||
          key === "Suggest something else" ||
          key === "Suggestions could not be generated. Please try again." ||
          key === "navigation.ideasForYou" ||
          key.startsWith("Conversation titles and starting suggestions") ||
          key.startsWith("customize.starters") ||
          key === "customize.promptLabel" ||
          key === "customize.promptText" ||
          key === "customize.emptyPrompts" ||
          key === "customize.addPrompt" ||
          key === "customize.resetGroup" ||
          key === "customize.requiredPrompts"
        ) {
          offenders.push(`${locale}/${name}: ${key}`);
        }
      }
    }
  }
  expect(offenders).toEqual([]);
});
