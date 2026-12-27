// Modified by the Gradus project, 2026.
// Finding the models of a provider and testing them.

import { fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { RegistryProbe } from "@/components/settings/RegistryControls";
import {
  providerRegistry, providerProbeInput, reconcileRegistrySave,
} from "@/lib/provider-registry";
import { modelTestFingerprint } from "@/lib/model-settings";
import { jsonResponse } from "@/tests/helpers/boundary";

initI18n("en");
import {
  registryTest, fixture, xai, mountHarness, registrySaves, resetRegistryTest,
} from "@/tests/helpers/provider-registry-workflow";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

/** A vendor no service table vouches for, on a connection shared across pages. */

beforeEach(resetRegistryTest);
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

it("invalidates tests on referenced key changes but keeps them after unrelated model edits", () => {
  const model = registryTest.live.services.llm.profiles[0].models[0];
  model.provider_ref = {
    service: "search",
    profile_id: "search",
    binding: "custom",
  };
  const before = modelTestFingerprint(registryTest.live, "llm", "legacy", "one");
  registryTest.live.services.llm.profiles[0].models[1].model = "changed-sibling";
  expect(modelTestFingerprint(registryTest.live, "llm", "legacy", "one")).toBe(before);
  registryTest.live.services.search.profiles[0].api_key = "rotated";
  expect(modelTestFingerprint(registryTest.live, "llm", "legacy", "one")).not.toBe(before);
});

it("reconciles a single model save without overwriting sibling or later typing", () => {
  const submitted = structuredClone(registryTest.live),
    current = structuredClone(registryTest.live),
    saved = structuredClone(registryTest.live);
  current.services.llm.profiles[0].models[1].model = "unsaved-sibling";
  saved.services.llm.profiles[0].models[0].name = "Saved name";
  const edit = {
    kind: "model" as const,
    service: "llm" as const,
    profile_id: "legacy",
    model: submitted.services.llm.profiles[0].models[0],
  };
  const next = reconcileRegistrySave(current, submitted, saved, edit);
  expect(next.services.llm.profiles[0].models[1].model).toBe("unsaved-sibling");
  expect(next.services.llm.profiles[0].models[0].name).toBe("Saved name");
  current.services.llm.profiles[0].models[0].name = "Typed during save";
  expect(
    reconcileRegistrySave(current, submitted, saved, edit).services.llm
      .profiles[0].models[0].name,
  ).toBe("Typed during save");
});

it("adopts a profile created by a newly added model so the row appears immediately", () => {
  const submitted = structuredClone(registryTest.live);
  const current = structuredClone(registryTest.live);
  const saved = structuredClone(registryTest.live);
  const profile = {
    id: "added-profile",
    name: "Added provider",
    binding: "custom",
    provider_ref: { connection_id: "added-connection" },
    models: [
      {
        id: "added-model",
        name: "Added model",
        model: "added-model",
        provider_ref: { connection_id: "added-connection" },
      },
    ],
  } as unknown as (typeof saved)["services"]["llm"]["profiles"][number];
  saved.services.llm.profiles.push(profile);

  const next = reconcileRegistrySave(current, submitted, saved, {
    kind: "model",
    service: "llm",
    profile_id: profile.id,
    model: profile.models[0],
  });

  expect(next.services.llm.profiles.at(-1)).toEqual(profile);
  expect(current.services.llm.profiles).toHaveLength(
    submitted.services.llm.profiles.length,
  );
});

it("discards an in-flight discovery after switching provider credentials", async () => {
  let finish!: (v: Response) => void;
  registryTest.probeHandler = () =>
    new Promise<Response>((resolve) => {
      finish = resolve;
    });
  const onResult = vi.fn();
  const view = render(
    <RegistryProbe
      input={{
        binding: "custom",
        base_url: "https://old.test",
        api_key: "old",
      }}
      onResult={onResult}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Test provider" }));
  view.rerender(
    <RegistryProbe
      input={{
        binding: "custom",
        base_url: "https://new.test",
        api_key: "new",
      }}
      onResult={onResult}
    />,
  );
  finish(jsonResponse({ status: "connected", models: [{ id: "stale" }] }));
  await waitFor(() => {
    const call = registryTest.fetchSpy.mock.calls.find(([url]) =>
      String(url).includes("/api/settings/test-provider"),
    );
    expect((call?.[1]?.signal as AbortSignal | undefined)?.aborted).toBe(true);
  });
  expect(onResult).not.toHaveBeenCalled();
});

it("sends the search proxy and explains JSON rejection from a Docker loopback address", async () => {
  const catalog = fixture();
  catalog.services.search.profiles = [{
    id: "search", name: "Local search", provider: "searxng",
    base_url: "http://localhost:8888", api_key: "", api_version: "",
    proxy: "http://proxy:3128", models: [],
  }];
  const source = providerRegistry(catalog).find((item) => item.provider === "searxng")!;
  registryTest.probeHandler = () =>
    jsonResponse({ status: "json_forbidden", models: [], http_status: 403 });
  render(<RegistryProbe input={providerProbeInput(source)} onResult={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Test provider" }));
  await waitFor(() => expect(screen.getByRole("status").textContent).toContain("search.formats"));
  expect(screen.getByRole("status").textContent).toContain("HTTP 403");
  expect(screen.getByRole("status").textContent).toContain("Gradus container");
  const probeCall = registryTest.calls.find((c) => c.pathname === "/api/settings/test-provider")!;
  expect((probeCall.json() as { proxy?: string }).proxy).toBe("http://proxy:3128");
});

it("shows an empty search result as a reachable API with an engine warning", () => {
  render(<RegistryProbe
    input={{ service: "search", binding: "searxng", base_url: "http://localhost:8888" }}
    discovery={{ status: "connected", models: [], warning: "empty_results" }}
    onResult={() => {}}
  />);
  expect(screen.getByRole("status").textContent).toContain("Provider connected");
  expect(screen.getByRole("status").textContent).toContain("enabled engines");
  expect(screen.getByRole("status").textContent).not.toContain("Gradus container");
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

it("does not reinterpret old broad multimodal discovery as generation support", () => {
  render(<RegistryProbe
    input={{ binding: "custom", base_url: "https://example.test/v1", api_key: "", service: "llm" }}
    discovery={{ status: "connected", models: [], capabilities: [{ category: "multimodal", evidence: "metadata" }] }}
    onResult={() => {}}
  />);
  expect(screen.queryByText("Detected")).toBeNull();
  expect(screen.getByText("Voice")).toBeTruthy();
});
