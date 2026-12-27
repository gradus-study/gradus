// MIT-licensed project file (not derived from DeepTutor sources).
// Adding models: they show at once, and can be made the default or removed.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
import {
  adminTest, providerCatalog, showSettings, saveThroughStore, resetAdminTest,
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

it("adds a model by provider, listed ID and display name", async () => {
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  expect(within(dialog).getByLabelText("Model ID")).toHaveValue(
    "deepseek-chat",
  );
  expect(within(dialog).getByLabelText("Display name")).toHaveValue(
    "deepseek-chat",
  );
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "DeepSeek Flash" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(adminTest.mocks.save).toHaveBeenCalledTimes(1));
  const edit = adminTest.mocks.save.mock.calls[0][0];
  expect(edit.kind).toBe("model");
  expect(edit.service).toBe("llm");
  expect(edit.profile_id).toMatch(/^llm-profile-/);
  expect(edit.model).toMatchObject({
    model: "deepseek-chat",
    name: "DeepSeek Flash",
    provider_ref: { connection_id: "c1", binding: "deepseek" },
  });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("lists a newly added model without a page reload", async () => {
  saveThroughStore();
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "DeepSeek Flash" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByText("DeepSeek Flash")).toBeTruthy();
  expect(screen.getByText("deepseek-chat")).toBeTruthy();
});

it("reflects set-default and delete for a newly added model immediately", async () => {
  saveThroughStore();
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "DeepSeek Flash" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await screen.findByText("DeepSeek Flash");
  const addedRow = () =>
    screen.getByText("DeepSeek Flash").closest("tr") as HTMLElement;
  fireEvent.click(
    within(addedRow()).getByRole("button", {
      name: "Set as default",
    }),
  );
  await waitFor(() => expect(adminTest.mocks.save).toHaveBeenCalledTimes(2));
  await waitFor(() =>
    expect(
      within(addedRow()).getByRole("button", {
        name: "Default model",
      }),
    ).toHaveAttribute("aria-pressed", "true"),
  );

  fireEvent.click(
    within(addedRow()).getByRole("button", {
      name: "More · DeepSeek Flash",
    }),
  );
  const menu = screen.getByRole("menu", { name: "More · DeepSeek Flash" });
  fireEvent.click(within(menu).getByRole("menuitem", { name: "Delete" }));
  await waitFor(() => expect(adminTest.mocks.save).toHaveBeenCalledTimes(3));
  await waitFor(() => expect(screen.queryByText("DeepSeek Flash")).toBeNull());
});

it("lists a newly added embedding model without a page reload", async () => {
  saveThroughStore();
  showSettings();
  render(<AdminModelsWorkspace initialTab="embedding" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "Second embedding" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByText("Second embedding")).toBeTruthy();
});

it("lists a newly added voice model without a page reload", async () => {
  saveThroughStore();
  showSettings({
    providers: {
      ...providerCatalog,
      tts: [
        {
          value: "deepseek",
          label: "DeepSeek",
          base_url: "https://api.deepseek.com",
          default_model: "tts-1",
        },
      ],
    },
  });
  render(<AdminModelsWorkspace initialTab="voice" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "Voice one" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByText("Voice one")).toBeTruthy();
});
