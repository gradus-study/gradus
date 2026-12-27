// MIT-licensed project file (not derived from DeepTutor sources).
// The rows of the models page: opening one, the default, and how a model is named.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
import ModelSelector from "@/components/chat/home/ModelSelector";
import type { LLMOption } from "@/lib/llm-options";
import {
  adminTest, showSettings, resetAdminTest,
} from "@/tests/helpers/admin-model-settings";

vi.mock("@/features/settings/store/SettingsStore", () => ({
  useSettings: () => adminTest.mocks.settings,
}));
vi.mock("@/lib/api", () => ({
  apiFetch: vi.fn(),
  apiUrl: (url: string) => url,
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (s: string, args?: Record<string, unknown>) =>
      s.replace(/{{(\w+)}}/g, (_, name) => String(args?.[name] ?? name)),
    i18n: { resolvedLanguage: "en", language: "en" },
  }),
}));
vi.mock("@/features/knowledge/api/engines", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getEmbeddingUsage: () => Promise.resolve([]),
}));

beforeEach(resetAdminTest);

it("opens a row from its more menu and sets it as the default", async () => {
  adminTest.live.services.llm.active_model_id = null;
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: /More · DS Flash/ }));
  fireEvent.click(
    screen.getByRole("menuitem", { name: "Context length (tokens)" }),
  );
  const context = screen.getByRole("spinbutton") as HTMLInputElement;
  await waitFor(() => expect(document.activeElement).toBe(context));

  fireEvent.click(screen.getByRole("button", { name: "Set as default" }));
  await waitFor(() => expect(adminTest.mocks.save).toHaveBeenCalledTimes(1));
  expect(adminTest.mocks.save).toHaveBeenCalledWith({
    kind: "default",
    service: "llm",
    profile_id: "llm-profile",
    model_id: "ds-flash",
  });
});

it("marks models by their own vendor and keeps the full display name", () => {
  const options: LLMOption[] = [
    {
      profile_id: "p1",
      model_id: "m1",
      profile_name: "DeepSeek account",
      model_name: "DeepSeek-Flash",
      model: "deepseek-flash",
      provider: "openai",
      provider_label: "Shared gateway",
      is_active_default: true,
    },
    {
      profile_id: "p2",
      model_id: "m2",
      profile_name: "Gemini account",
      model_name: "Gemini-Flash",
      model: "gemini-flash",
      provider: "openai",
      provider_label: "Shared gateway",
      is_active_default: false,
    },
    {
      profile_id: "p3",
      model_id: "m3",
      profile_name: "Mystery account",
      model_name: "Mystery",
      model: "custom-model-1",
      provider: "openai",
      provider_label: "Shared gateway",
      is_active_default: false,
    },
  ];
  render(
    <ModelSelector
      options={options}
      activeDefault={{ profile_id: "p1", model_id: "m1" }}
      value={null}
      loading={false}
      error={false}
      onChange={() => {}}
    />,
  );

  const trigger = screen.getByRole("button", {
    name: "Select model: DeepSeek-Flash",
  });
  expect(trigger.querySelector("[data-provider-mark]")).toBeNull();
  expect(
    trigger.querySelector("img")?.getAttribute("src"),
  ).toBe("/provider-icons/deepseek-color.svg");

  fireEvent.click(trigger);
  const rows = screen.getAllByRole("button", { name: /-Flash \|/ });
  expect(rows.map((row) => row.getAttribute("aria-label"))).toEqual([
    "DeepSeek-Flash | DeepSeek account",
    "Gemini-Flash | Gemini account",
  ]);
  expect(
    rows.map((row) => row.querySelector("img")?.getAttribute("src")),
  ).toEqual([
    "/provider-icons/deepseek-color.svg",
    "/provider-icons/gemini-color.svg",
  ]);
  expect(
    rows.every((row) => row.querySelector("[data-provider-mark]") === null),
  ).toBe(true);

  const fallbackRow = screen.getByRole("button", {
    name: "Mystery | Mystery account",
  });
  expect(fallbackRow.querySelector("img")).toBeNull();
  expect(
    fallbackRow.querySelector("svg")?.getAttribute("aria-hidden"),
  ).toBe("true");
});

it("shows one table per model type, with no enable column", () => {
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  const tabs = screen.getAllByRole("tab");
  expect(tabs.map((tab) => tab.textContent)).toEqual([
    "Language",
    "Embedding",
    "Voice",
  ]);
  expect(tabs[0]).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText("DS Flash")).toBeTruthy();
  const languageTable = screen.getByRole("table");
  expect(within(languageTable).queryByText("Embedding")).toBeNull();
  expect(
    within(languageTable).queryByText("text-embedding-3-small"),
  ).toBeNull();
  expect(
    screen.queryByRole("columnheader", { name: /enable/i }),
  ).toBeNull();
  expect(screen.getByText("deepseek-flash")).toBeTruthy();
  expect(screen.getByText("DeepSeek")).toBeTruthy();

  fireEvent.click(screen.getByRole("tab", { name: "Embedding" }));
  expect(screen.queryByText("DS Flash")).toBeNull();
  expect(screen.getByText("text-embedding-3-small")).toBeTruthy();

  // Context and capability fields exist only for language models, so the
  // embedding row's menu must not offer routes into a panel that omits them.
  fireEvent.click(screen.getByRole("button", { name: "More · Embedding" }));
  const embeddingMenu = screen.getByRole("menu", {
    name: "More · Embedding",
  });
  expect(
    within(embeddingMenu).queryByRole("menuitem", {
      name: "Context length (tokens)",
    }),
  ).toBeNull();
  expect(
    within(embeddingMenu).getByRole("menuitem", { name: "Test connection" }),
  ).toBeTruthy();
});

it("renders the row more menu outside the table's clipping container", () => {
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: /More · DS Flash/ }));
  const menu = screen.getByRole("menu", { name: /More · DS Flash/ });

  // The table wrapper owns overflow-x-auto for narrow screens. A menu inside
  // it would be cut off at the card edge, so the menu lives on document.body.
  expect(menu.closest("table")).toBeNull();
  expect(menu.closest(".overflow-x-auto")).toBeNull();
  expect(menu.parentElement).toBe(document.body);
  expect(
    within(menu).getByRole("menuitem", { name: "Context length (tokens)" }),
  ).toBeTruthy();
});
