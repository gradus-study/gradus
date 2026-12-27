// Modified by the Gradus project, 2026.
// Which providers and models are offered, and drafts of a new model that outlive a reload.

import { act, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { type SettingsContextValue } from "@/features/settings/store/SettingsStore";
import { RegistryProbe } from "@/components/settings/RegistryControls";
import { providerRegistry, providerServiceSupport, updateProvider } from "@/lib/provider-registry";
import { AddProviderPanel } from "@/components/settings/AddProviderPanel";

initI18n("en");
import {
  registryTest, mountHarness, resetRegistryTest,
} from "@/tests/helpers/provider-registry-workflow";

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

it("failed reprobes replace stale discovery instead of retaining a green capability result", async () => {
  registryTest.probeHandler = () => Promise.reject(new Error("network"));
  const onResult = vi.fn();
  render(<RegistryProbe input={{ binding: "custom", base_url: "https://gateway.test/v1" }} discovery={{ status: "connected", models: [{ id: "old" }] }} onResult={onResult} />);
  fireEvent.click(screen.getByRole("button", { name: "Test provider" }));
  await waitFor(() => expect(onResult).toHaveBeenCalledWith(expect.objectContaining({ status: "unreachable", models: [] })));
  expect(screen.queryByText("Model list retrieved. Test a specific model to verify inference access.")).toBeNull();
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
