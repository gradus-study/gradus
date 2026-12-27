// Modified by the Gradus project, 2026.
// Which providers and models are offered, and drafts of a new model that outlive a reload.

import { act, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { type SettingsContextValue } from "@/features/settings/store/SettingsStore";
import { providerRegistry, providerServiceSupport, updateProvider } from "@/lib/provider-registry";
import { AddProviderPanel } from "@/components/settings/AddProviderPanel";
import {
  registryTest, xai, mountHarness, registrySaves, resetRegistryTest,
} from "@/tests/helpers/provider-registry-workflow";

initI18n("en");

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

/** A vendor no service table vouches for, on a connection shared across pages. */

beforeEach(resetRegistryTest);

it("keeps explicit disabled services out of new model choices even in custom mode", async () => {
  registryTest.live.services.llm.profiles[0].service_overrides = { tts: { enabled: false } };
  await mountHarness("voice");
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  fireEvent.click(screen.getByLabelText("Show other providers for custom integration"));
  expect(within(screen.getByLabelText("Configured provider")).queryByRole("option", { name: "My account" })).toBeNull();
  expect(registryTest.live.services.llm.profiles[0].models).toHaveLength(2);
});

it("uses live service metadata while manual choices survive reprobes and credential edits", () => {
  const source = providerRegistry(registryTest.live)[0];
  source.source.discovery = { status: "connected", models: [], capabilities: [{ category: "tts", evidence: "metadata" }] };
  const providers = { llm: [], tts: [] } as unknown as SettingsContextValue["providers"];
  expect(providerServiceSupport(source, "tts", [], providers)).toEqual({ enabled: true, evidence: "detected" });
  updateProvider(registryTest.live, source.ref, "service_overrides", { tts: { enabled: false }, stt: { enabled: true, binding: "custom" } });
  expect(source.source.discovery?.status).toBe("connected");
  expect(providerServiceSupport(source, "tts", [], providers)).toEqual({ enabled: false, evidence: "manual" });
  updateProvider(registryTest.live, source.ref, "api_key", "rotated");
  expect(source.source.discovery).toBeUndefined();
  expect(providerServiceSupport(source, "stt", [], providers)).toEqual({ enabled: true, evidence: "manual" });
});

it("categorizes cross-service providers without duplicating accounts and supports search", () => {
  const props = {
    options: [
      { value: "a", label: "Aggregate", services: ["llm", "tts"] as const },
      { value: "b", label: "Search only", services: ["search"] as const },
      { value: "custom", label: "Custom", services: [] },
    ].map((p) => ({ ...p, services: [...p.services] })),
    vendor: "",
    onVendor: vi.fn(),
    onCreate: vi.fn(),
    onCancel: vi.fn(),
  };
  render(<AddProviderPanel {...props} />);
  fireEvent.click(screen.getByRole("button", { name: "Multiple services" }));
  expect(screen.getByRole("radio", { name: "Aggregate" })).toBeTruthy();
  expect(screen.queryByRole("radio", { name: "Search only" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "All" }));
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "Search only" } });
  expect(screen.getAllByRole("radio")).toHaveLength(1);
  expect(screen.getByRole("radio", { name: "Search only" })).toBeTruthy();
});

it("preserves typed add model input when the catalog gains another model", async () => {
  window.history.replaceState(null, "", "/settings/llm?add=1&service=llm&provider=llm%3Alegacy");
  await mountHarness("llm");
  fireEvent.change(screen.getByLabelText("Model ID"), { target: { value: "custom-unsaved" } });
  registryTest.live.services.llm.profiles[0].models.push({ id: "arrived", name: "Arrived", model: "arrived" });
  await act(async () => {
    await registryTest.settingsState.reloadSettings();
  });
  expect((screen.getByLabelText("Model ID") as HTMLInputElement).value).toBe("custom-unsaved");
  expect(new URLSearchParams(window.location.search).get("model")).toBe("custom-unsaved");
});

it("restores a typed add model across a remount", async () => {
  window.history.replaceState(null, "", "/settings/llm?add=1&service=llm&provider=llm%3Alegacy&model=custom-unsaved");
  const view = await mountHarness("llm");
  await screen.findByRole("region", { name: "Add model" });
  expect((screen.getByLabelText("Model ID") as HTMLInputElement).value).toBe("custom-unsaved");
  fireEvent.change(screen.getByLabelText("Configured provider"), { target: { value: "" } });
  expect(new URLSearchParams(window.location.search).has("provider")).toBe(false);
  view.unmount();
  await mountHarness("llm");
  await screen.findByRole("region", { name: "Add model" });
  expect((screen.getByLabelText("Configured provider") as HTMLSelectElement).value).toBe("");
});

it("restores a model draft before a provider has been selected", async () => {
  window.history.replaceState(null, "", "/settings/llm?add=1&service=llm");
  const view = await mountHarness("llm");
  await screen.findByRole("region", { name: "Add model" });
  fireEvent.change(screen.getByLabelText("Model ID"), {
    target: { value: "custom-unsaved" },
  });
  expect(new URLSearchParams(window.location.search).get("model")).toBe("custom-unsaved");
  view.unmount();
  await mountHarness("llm");
  await screen.findByRole("region", { name: "Add model" });
  expect((screen.getByLabelText("Configured provider") as HTMLSelectElement).value).toBe("");
  expect((screen.getByLabelText("Model ID") as HTMLInputElement).value).toBe("custom-unsaved");
});

it("only offers search engines with a supported adapter", async () => {
  registryTest.live.connections = [xai()];
  await mountHarness("search");
  fireEvent.click(screen.getByRole("button", { name: "Add search configuration" }));
  const select = screen.getByLabelText("Configured provider");
  expect(within(select).queryByRole("option", { name: "xAI" })).toBeNull();
  expect(within(select).getByRole("option", { name: "Search account" })).toBeTruthy();
});

it("offers unverified embedding providers after opting into custom integration", async () => {
  registryTest.live.connections = [xai()];
  await mountHarness("embedding");
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const select = screen.getByLabelText("Configured provider");
  expect(within(select).queryByRole("option", { name: "xAI" })).toBeNull();
  fireEvent.click(screen.getByLabelText("Show other providers for custom integration"));
  expect(within(select).getByRole("option", { name: "xAI" })).toBeTruthy();
  fireEvent.change(select, { target: { value: "connection:x" } });
  fireEvent.change(screen.getByLabelText("Model ID"), {
    target: { value: "text-embedding-3-small" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await waitFor(() => expect(registrySaves()).toHaveLength(1));
  expect(
    await screen.findByRole("region", { name: "Model connection test" }),
  ).toBeTruthy();
  const profile = registryTest.settingsState.catalog.services.embedding.profiles.at(-1)!;
  // `custom` is the OpenAI-compatible binding, whose embedding endpoint the
  // backend derives from the connection URL.
  expect(profile.models[0].provider_ref).toMatchObject({
    connection_id: "x",
    binding: "custom",
  });
  // Let the editor's usage fetch land so its state update stays in this test.
  await waitFor(() => expect(screen.queryByText("Loading...")).toBeNull());
});

it("only lists and creates voice model types", async () => {
  const included = ["tts", "stt"] as const;
  const excluded = [] as const;
  const first = "Text-to-Speech";
  const second = "Speech-to-Text";
  for (const service of included) {
    registryTest.live.services[service].profiles = [{
      ...structuredClone(registryTest.live.services.llm.profiles[0]),
      id: service,
      models: [{ id: service, model: `${service}-model`, name: `${service}-model` }],
    }];
  }
  await mountHarness("voice");
  for (const service of included) expect(screen.getAllByText(`${service}-model`).length).toBeGreaterThan(0);
  for (const service of excluded) expect(screen.queryByText(`${service}-model`)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const select = screen.getByRole("combobox", { name: "Model type" });
  expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual([first, second]);
  expect((select as HTMLSelectElement).value).toBe(included[0]);
});
