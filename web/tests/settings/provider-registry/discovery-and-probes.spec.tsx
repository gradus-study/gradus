// Modified by the Gradus project, 2026.
// Finding the models of a provider and testing them.

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { RegistryProbe } from "@/components/settings/RegistryControls";
import {
  providerRegistry, providerProbeInput,
} from "@/lib/provider-registry";
import { modelTestFingerprint } from "@/lib/model-settings";
import { jsonResponse } from "@/tests/helpers/boundary";
import {
  registryTest, fixture, resetRegistryTest,
} from "@/tests/helpers/provider-registry-workflow";

initI18n("en");

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

/** A vendor no service table vouches for, on a connection shared across pages. */

beforeEach(resetRegistryTest);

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

it("does not reinterpret old broad multimodal discovery as generation support", () => {
  render(<RegistryProbe
    input={{ binding: "custom", base_url: "https://example.test/v1", api_key: "", service: "llm" }}
    discovery={{ status: "connected", models: [], capabilities: [{ category: "multimodal", evidence: "metadata" }] }}
    onResult={() => {}}
  />);
  expect(screen.queryByText("Detected")).toBeNull();
  expect(screen.getByText("Voice")).toBeTruthy();
});

it("failed reprobes replace stale discovery instead of retaining a green capability result", async () => {
  registryTest.probeHandler = () => Promise.reject(new Error("network"));
  const onResult = vi.fn();
  render(<RegistryProbe input={{ binding: "custom", base_url: "https://gateway.test/v1" }} discovery={{ status: "connected", models: [{ id: "old" }] }} onResult={onResult} />);
  fireEvent.click(screen.getByRole("button", { name: "Test provider" }));
  await waitFor(() => expect(onResult).toHaveBeenCalledWith(expect.objectContaining({ status: "unreachable", models: [] })));
  expect(screen.queryByText("Model list retrieved. Test a specific model to verify inference access.")).toBeNull();
});
