import { describe, expect, it } from "vitest";

import { labels as MIGRATION_FEATURE_LABELS } from "@/features/settings/sections/DataMigrationSettingsSection";
import { CAPABILITY_LABELS } from "@/features/settings/sections/ToolsSettingsSection";

// Learning features are displayed with their plain
// names in English and Chinese.
const MIGRATION_LABELS = [
  { feature: "learning", en: "Course", zh: "课程" },
] as const;

describe("DataMigrationSettingsSection feature labels", () => {
  it.each(MIGRATION_LABELS)(
    "shows $en / $zh for $feature",
    ({ feature, en, zh }) => {
      expect(MIGRATION_FEATURE_LABELS[feature]).toEqual([en, zh]);
    },
  );
});

describe("ToolsSettingsSection capability labels", () => {
  it.each([
    { capability: "mastery", en: "Course", zh: "课程" },
  ])("names $capability as $en / $zh", ({ capability, en, zh }) => {
    expect(CAPABILITY_LABELS[capability]).toEqual({ en, zh });
  });
});
