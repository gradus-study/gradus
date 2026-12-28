// MIT-licensed project file (not derived from DeepTutor sources).
import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";

import { KnowledgeSearchBar } from "@/features/ui-layout/tm/knowledge/KnowledgeSearchBar";
import i18n from "i18next";
import { ensureLanguage, initI18n } from "@/i18n/init";

initI18n("en");
afterEach(async () => {
  await act(() => i18n.changeLanguage("en"));
});

it.each([
  ["zh", "未分类 (6)"],
  ["en", "Untagged (6)"],
])("names books without a discipline in words (%s)", async (language, option) => {
  await ensureLanguage(language as "zh" | "en");
  await i18n.changeLanguage(language);
  render(
    <KnowledgeSearchBar
      search=""
      onSearchChange={vi.fn()}
      discipline={null}
      onDisciplineChange={vi.fn()}
      facets={[{ value: "unknown", count: 6 }]}
      canUpload={false}
      onUpload={vi.fn()}
    />,
  );
  expect(await screen.findByRole("option", { name: option })).toBeTruthy();
});
