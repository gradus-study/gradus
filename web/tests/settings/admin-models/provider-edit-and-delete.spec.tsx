// MIT-licensed project file (not derived from DeepTutor sources).
// Editing and deleting a provider: what is saved, how its key is shown, what blocks a removal.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AdminProvidersWorkspace } from "@/components/settings/admin/AdminProvidersWorkspace";
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
import { adminTest, showSettings, resetAdminTest } from "@/tests/helpers/admin-model-settings";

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
it("edits a provider field with inline Apply and restores server value on Cancel", async () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /^DeepSeek/ }));
  const address = screen.getByLabelText("Address") as HTMLInputElement;
  expect(address.placeholder).toBe("https://api.deepseek.com");
  expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
  fireEvent.change(address, {
    target: { value: "https://api.deepseek.com/v1" },
  });
  fireEvent.blur(address);
  expect(adminTest.mocks.save).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Apply" }));
  await waitFor(() => expect(adminTest.mocks.save).toHaveBeenCalledTimes(1));
  expect(adminTest.mocks.save).toHaveBeenCalledWith({
    kind: "provider",
    ref: { connection_id: "c1" },
    fields: {
      base_url: "https://api.deepseek.com/v1",
      discovery: null,
    },
  });

  fireEvent.change(screen.getByLabelText("Address"), {
    target: { value: "https://discarded.test/v1" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect((screen.getByLabelText("Address") as HTMLInputElement).value).toBe("");
  expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
  expect(adminTest.mocks.save).toHaveBeenCalledTimes(1);
});

it("never renders a stored key, and only asks for a replacement on request", () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  expect(screen.getAllByText(/Key set/).length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("button", { name: /^DeepSeek/ }));
  expect(screen.queryByDisplayValue("***")).toBeNull();
  expect(screen.queryByText("***")).toBeNull();
  expect(screen.queryByLabelText("API key")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Replace key" }));
  const input = screen.getByLabelText("API key") as HTMLInputElement;
  expect(input.type).toBe("password");
  expect(input.value).toBe("");
  // Merely opening the replacement field must not show an active Apply button:
  // that would silently erase the key that is already stored.
  expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
});

it("locks the saved name of a custom provider", async () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /^Custom gateway/ }));
  const name = screen.getByLabelText("Name") as HTMLInputElement;
  expect(name).toHaveValue("Custom gateway");
  expect(name).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Address"), {
    target: { value: "https://gateway.test/v2" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Apply" }));
  await waitFor(() => expect(adminTest.mocks.save).toHaveBeenCalledTimes(1));
  expect(adminTest.mocks.save.mock.calls[0][0].fields).toEqual({
    base_url: "https://gateway.test/v2",
    discovery: null,
  });
});

it("blocks deleting a provider that still owns models and says why", () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /More · DeepSeek/ }));
  const remove = screen.getByRole("menuitem", { name: "Delete" });
  expect(remove).toBeDisabled();
  expect(screen.getByText("In use by 2 models")).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: /More · Custom gateway/ }));
  const customMenu = screen.getByRole("menu", {
    name: "More · Custom gateway",
  });
  expect(
    within(customMenu).getByRole("menuitem", { name: "Delete" }),
  ).not.toBeDisabled();
});

it("deletes an unused provider after confirmation", async () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /More · Custom gateway/ }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(adminTest.mocks.save).toHaveBeenCalledTimes(1));
  expect(adminTest.mocks.save).toHaveBeenCalledWith({
    kind: "provider",
    ref: { connection_id: "c2" },
    delete: true,
  });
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
