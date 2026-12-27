// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from "vitest";
import enApp from "@/locales/en/app.json";
import zhApp from "@/locales/zh/app.json";
import { GROUP_TEXT, TASK_TEXT } from "@/components/settings/TaskModelsWorkspace";

const en = enApp as Record<string, string>;
const zh = zhApp as Record<string, string>;

describe("task model copy coverage", () => {
  it("provides translated en and zh strings for every task label, detail, and group heading", () => {
    const strings = [
      ...Object.values(TASK_TEXT).flatMap((entry) => [entry.label, entry.detail]),
      ...Object.values(GROUP_TEXT),
    ];

    expect(strings.length).toBeGreaterThanOrEqual(12);
    for (const key of strings) {
      expect(en[key], `missing en key: ${key}`).toBeTruthy();
      expect(zh[key], `missing zh key: ${key}`).toBeTruthy();
      expect(zh[key], `untranslated zh key: ${key}`).not.toBe(key);
    }
  });
});
