// Modified by the Gradus project, 2026.
// What the models page shows of the saved providers and models.

import { fireEvent, screen, within, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { flattenModels, providerRegistry } from "@/lib/provider-registry";

initI18n("en");
import {
  registryTest, mountHarness, registrySaves, resetRegistryTest,
} from "@/tests/helpers/provider-registry-workflow";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

/** A vendor no service table vouches for, on a connection shared across pages. */

beforeEach(resetRegistryTest);
it("projects old accounts and models without rewriting stored data or combining accounts", () => {
  const before = structuredClone(registryTest.live);
  expect(providerRegistry(registryTest.live).map((p) => p.id)).toEqual([
    "llm:legacy",
    "search:search",
  ]);
  expect(flattenModels(registryTest.live, ["llm"]).map((r) => r.model?.id)).toEqual([
    "one",
    "two",
  ]);
  expect(registryTest.live).toEqual(before);
});

it("keeps a flat model list, shows the selected identity, and never exposes credentials in model pages", async () => {
  await mountHarness("llm");
  fireEvent.click(screen.getByRole("button", { name: /My account.*Two/ }));
  const editor = screen.getByRole("region", { name: "Model settings" });
  expect(within(editor).getByRole("heading", { name: "Two" })).toBeTruthy();
  expect(within(editor).getByLabelText("Model ID")).toHaveValue("model-two");
  expect(within(editor).getByLabelText("Context length (tokens)")).toHaveValue(
    128000,
  );
  expect(screen.queryByLabelText("API key")).toBeNull();
  expect(screen.queryByLabelText("Provider URL")).toBeNull();
  expect(registryTest.settingsState.catalog.services.llm.active_model_id).toBe("one");
  fireEvent.click(within(editor).getByRole("button", { name: "Rename model" }));
  fireEvent.change(
    within(editor).getByRole("textbox", { name: "Rename model" }),
    { target: { value: "My reasoning model" } },
  );
  fireEvent.click(within(editor).getByRole("button", { name: "Apply" }));
  await waitFor(() =>
    expect(
      within(editor).getByRole("heading", { name: "My reasoning model" }),
    ).toBeTruthy(),
  );
  expect(registryTest.settingsState.catalog.services.llm.profiles[0].models[1].id).toBe(
    "two",
  );
});

it("requires a model ID before creating the row and saves it directly on Continue", async () => {
  await mountHarness("llm");
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  fireEvent.change(screen.getByLabelText("Configured provider"), {
    target: { value: "llm:legacy" },
  });
  const continueButton = screen.getByRole("button", { name: "Continue" });
  expect(continueButton).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Model ID"), {
    target: { value: "custom/model-id" },
  });
  expect(continueButton).not.toBeDisabled();
  fireEvent.click(continueButton);
  await waitFor(() => expect(registrySaves()).toHaveLength(1));
  const editor = await screen.findByRole("region", { name: "Model settings" });
  expect(
    within(editor).getByRole("heading", { name: "custom/model-id" }),
  ).toBeTruthy();
  expect(within(editor).queryByRole("button", { name: "Save model" })).toBeNull();
  const added = registryTest.settingsState.catalog.services.llm.profiles
    .flatMap((p) => p.models)
    .find((m) => m.model === "custom/model-id");
  expect(added).toMatchObject({
    model: "custom/model-id",
    name: "custom/model-id",
    provider_ref: expect.objectContaining({ profile_id: "legacy" }),
  });
});

it("prefills the add panel with the provider's default model", async () => {
  await mountHarness("llm", {
    llm: [{ value: "custom", label: "Custom", base_url: "", default_model: "auto-model" }],
  });
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  fireEvent.change(screen.getByLabelText("Configured provider"), {
    target: { value: "llm:legacy" },
  });
  expect(screen.getByLabelText("Model ID")).toHaveValue("auto-model");
  expect(screen.getByRole("button", { name: "Continue" })).not.toBeDisabled();
});

it("restores the add panel from the URL so a refresh shows the same surface", async () => {
  window.history.replaceState(
    null,
    "",
    "/settings/llm?add=1&provider=llm%3Alegacy",
  );
  await mountHarness("llm");
  expect(screen.getByRole("region", { name: "Add model" })).toBeTruthy();
  expect(screen.getByLabelText("Configured provider")).toHaveValue("llm:legacy");
});

it("opens exactly the model named by profile and model query parameters", async () => {
  window.history.replaceState(
    null,
    "",
    "/settings/llm?profile=legacy&model=two",
  );
  await mountHarness("llm");
  const editor = screen.getByRole("region", { name: "Model settings" });
  expect(within(editor).getByRole("heading", { name: "Two" })).toBeTruthy();
  expect(within(editor).getByLabelText("Model ID")).toHaveValue("model-two");
});

it("rejects a blank model ID on inline Apply without saving", async () => {
  window.history.replaceState(
    null,
    "",
    "/settings/llm?profile=legacy&model=two",
  );
  await mountHarness("llm");
  const editor = screen.getByRole("region", { name: "Model settings" });
  fireEvent.change(within(editor).getByLabelText("Model ID"), {
    target: { value: "" },
  });
  fireEvent.click(within(editor).getByRole("button", { name: "Apply" }));
  expect(within(editor).getByRole("alert").textContent).toBe(
    "Model ID is required.",
  );
  expect(registrySaves()).toHaveLength(0);
});

it("search is a flat engine configuration without a fake context or model ID", async () => {
  await mountHarness("search");
  fireEvent.click(
    screen.getByRole("button", { name: /Search account.*Search account/ }),
  );
  expect(screen.getByLabelText("Maximum results")).toHaveValue(5);
  expect(screen.queryByLabelText("Model ID")).toBeNull();
  expect(screen.queryByLabelText("Context length (tokens)")).toBeNull();
});
