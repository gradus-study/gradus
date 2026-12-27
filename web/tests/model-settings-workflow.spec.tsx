// Modified by the Gradus project, 2026.
import React, { useLayoutEffect } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  detachProfileConnection,
  reconcileProviderSave,
  providerGroups,
  addDiscoveredModels,
} from "@/lib/model-settings";
import { useSettings, type Catalog } from "@/features/settings/store/SettingsStore";
import { ModelTestPanel } from "@/components/settings/ModelTestPanel";
import { ProviderModelDiscovery } from "@/components/settings/ProviderModelDiscovery";
import type { RegistryEdit } from "@/lib/provider-registry";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";
import { renderWithSettings } from "@/tests/helpers/settings-shell";

vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, args?: any) =>
      key.replace(/{{(\w+)}}/g, (_, name) => String(args?.[name] ?? name)),
  }),
}));
function fixture(): Catalog {
  const profiles = ["one", "two"].map((id) => ({
    id,
    name: "Same vendor",
    binding: "custom",
    base_url: "https://example.invalid/v1",
    api_key: "***",
    api_version: "",
    models: [
      {
        id: `${id}-model`,
        name: "Saved name",
        model: `${id}-model`,
        context_window: "65536",
        future: "keep",
      },
    ],
  }));
  return {
    version: 1,
    connections: [],
    services: Object.fromEntries(
      [
        "llm",
        "task",
        "embedding",
        "search",
        "tts",
        "stt",
      ].map((service) => [
        service,
        {
          active_profile_id: service === "llm" ? "one" : null,
          active_model_id: service === "llm" ? "one-model" : null,
          profiles: service === "llm" ? profiles : [],
        },
      ]),
    ),
  } as unknown as Catalog;
}

/** The provider probe the discovery panel asks; everything else is the settings server below. */
const providerProbe = vi.fn<() => Promise<Response>>();
const registry = vi.fn<(edit: RegistryEdit) => void>();
let live: Catalog;
let calls: RecordedFetch[];

/** The model test's event stream, which the browser opens as an EventSource. */
class Stream {
  static latest: Stream;
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  close = vi.fn();
  constructor() {
    Stream.latest = this;
  }
  emit(entry: object) {
    this.onmessage?.({ data: JSON.stringify(entry) });
  }
}

beforeEach(() => {
  live = fixture();
  providerProbe.mockReset();
  registry.mockReset();
  vi.stubGlobal("EventSource", Stream);
  ({ calls } = stubFetch((request) => {
    if (request.pathname === "/api/settings" && request.method === "GET") {
      return jsonResponse({ ui: { theme: "light", language: "en" }, catalog: live });
    }
    if (request.pathname === "/api/settings/test-provider") return providerProbe();
    if (request.pathname === "/api/settings/tests/llm/start") return jsonResponse({ run_id: "run-1" });
    if (request.pathname === "/api/settings/apply/registry" && request.method === "POST") {
      const edit = request.json() as RegistryEdit;
      registry(edit);
      if (edit.kind === "model" && edit.model) {
        const profile = live.services.llm.profiles.find((item) => item.id === edit.profile_id)!;
        profile.models = profile.models.map((item) =>
          item.id === edit.model!.id ? structuredClone(edit.model!) : item,
        );
      }
      return jsonResponse({ catalog: live });
    }
    return undefined;
  }));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("provider/model settings", () => {
  it("projects old providers without merging accounts or changing any persisted fields", () => {
    const catalog = fixture();
    const before = structuredClone(catalog);
    const groups = providerGroups(catalog);
    expect(groups.map((group) => group.id)).toEqual(["llm:one", "llm:two"]);
    expect(catalog).toEqual(before);
    const profile = catalog.services.llm.profiles[0];
    addDiscoveredModels(profile, ["one-model", "new-model", "new-model"]);
    expect(profile.models).toHaveLength(2);
    expect(profile.models[0]).toEqual(
      before.services.llm.profiles[0].models[0],
    );
    expect(catalog.services.llm.active_model_id).toBe("one-model");
  });

  it("preserves new typing, unrelated drafts and selection while a provider save completes", () => {
    const submitted = fixture();
    submitted.services.llm.profiles[0].api_key = "new-secret";
    const live = structuredClone(submitted);
    live.services.llm.profiles[0].api_key = "***";
    const edited = structuredClone(submitted);
    edited.services.llm.profiles[1].name = "Unsaved other account";
    edited.services.llm.active_profile_id = "two";
    edited.services.llm.active_model_id = "two-model";
    const normalized = reconcileProviderSave(
      edited,
      submitted,
      live,
      "llm",
      "one",
    );
    expect(normalized.services.llm.profiles[0].api_key).toBe("***");
    expect(normalized.services.llm.profiles[1].name).toBe(
      "Unsaved other account",
    );
    expect(normalized.services.llm.active_profile_id).toBe("two");
    edited.services.llm.profiles[0].models[0].model = "typed-during-save";
    expect(
      reconcileProviderSave(edited, submitted, live, "llm", "one"),
    ).toEqual(edited);
    edited.services.llm.profiles.shift();
    expect(
      reconcileProviderSave(edited, submitted, live, "llm", "one"),
    ).toEqual(edited);
  });

  it("discards a provider probe after its address changes, including a late response", async () => {
    let finish!: (value: Response) => void;
    providerProbe.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const onPickMany = vi.fn();
    const view = render(
      <ProviderModelDiscovery
        input={{ binding: "custom", base_url: "https://old.invalid" }}
        onPickMany={onPickMany}
      />,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Test provider connection" }),
    );
    view.rerender(
      <ProviderModelDiscovery
        input={{ binding: "custom", base_url: "https://new.invalid" }}
        onPickMany={onPickMany}
      />,
    );
    await act(async () =>
      finish(
        jsonResponse({
          status: "connected",
          models: [{ id: "stale-model" }],
        }),
      ),
    );
    expect(screen.queryByText("stale-model")).toBeNull();
    expect(onPickMany).not.toHaveBeenCalled();
  });

  it("keeps newly entered shared credentials when switching to an independent provider", () => {
    const catalog = fixture();
    catalog.connections = [
      {
        id: "shared",
        name: "Shared",
        provider: "custom",
        api_key: "new-key",
        base_url: "https://new.invalid/v1",
        api_version: "v2",
        extra_headers: { "X-Account": "new-header" },
      },
    ];
    const profile = catalog.services.llm.profiles[0];
    profile.connection_id = "shared";
    detachProfileConnection(catalog, "llm", profile);
    expect(profile.connection_id).toBeUndefined();
    expect(profile.api_key).toBe("new-key");
    expect(profile.base_url).toBe("https://new.invalid/v1");
    expect(profile.extra_headers).toEqual({ "X-Account": "new-header" });
    expect(profile.models[0].context_window).toBe("65536");
    expect(catalog.connections).toHaveLength(1);
  });

  it("tests the inactive model on screen and applies metadata to that model only", async () => {
    let settings!: ReturnType<typeof useSettings>;
    /** The panel as the models page shows it: for the second account's model, read from the store. */
    function SecondModelPanel() {
      const current = useSettings();
      useLayoutEffect(() => {
        settings = current;
      });
      const profile = current.catalog.services.llm.profiles.find((item) => item.id === "two");
      return profile ? (
        <ModelTestPanel service="llm" profile={profile} model={profile.models[0]} />
      ) : null;
    }
    await renderWithSettings(<SecondModelPanel />, calls);

    fireEvent.click(screen.getByRole("button", { name: "Test model" }));
    // The probe addresses the model on screen; the saved default stays "one".
    await waitFor(() =>
      expect(calls.some((call) => call.pathname === "/api/settings/tests/llm/start")).toBe(true),
    );
    const probe = calls.find((call) => call.pathname === "/api/settings/tests/llm/start")!;
    const probed = (probe.json() as { catalog: Catalog }).catalog.services.llm;
    expect([probed.active_profile_id, probed.active_model_id]).toEqual(["two", "two-model"]);
    await waitFor(() => expect(Stream.latest).toBeDefined());
    act(() => {
      Stream.latest.emit({ type: "context_window", context_window: 128000, source: "metadata" });
      Stream.latest.emit({ type: "completed", message: "OK" });
    });

    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Use detected value" }),
      );
    });
    await waitFor(() => expect(registry).toHaveBeenCalledTimes(1));
    expect(registry).toHaveBeenCalledWith({
      kind: "model",
      service: "llm",
      profile_id: "two",
      model: expect.objectContaining({
        id: "two-model",
        context_window: "128000",
      }),
    });
    await waitFor(() =>
      expect(settings.catalog.services.llm.profiles[1].models[0].context_window).toBe("128000"),
    );
    expect(settings.catalog.services.llm.profiles[0].models[0].context_window).toBe(
      "65536",
    );
    expect(settings.catalog.services.llm.active_profile_id).toBe("one");

    // The account's address changes on the server: the old result no longer speaks for it.
    live.services.llm.profiles[1].base_url = "https://changed.invalid/v1";
    await act(async () => {
      await settings.reloadSettings();
    });
    expect(screen.queryByText("Model responded successfully")).toBeNull();
    expect(
      screen.getByText(
        "Settings changed since the last test. Test again to verify them.",
      ),
    ).toBeVisible();
  });

  it("adds multiple discovered models without replacing already configured models", async () => {
    providerProbe.mockImplementation(async () =>
      jsonResponse({
        status: "connected",
        models: [{ id: "existing" }, { id: "new-a" }, { id: "new-b" }],
      }),
    );
    const onPickMany = vi.fn();
    render(
      <ProviderModelDiscovery
        input={{
          binding: "custom",
          base_url: "https://example.invalid/v1",
          api_key: "test-key",
        }}
        selectedModels={["existing"]}
        onPickMany={onPickMany}
      />,
    );
    await act(async () =>
      fireEvent.click(
        screen.getByRole("button", { name: "Test provider connection" }),
      ),
    );
    expect(
      screen.getByRole("checkbox", { name: /existing/ }),
    ).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: "new-a" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "new-b" }));
    fireEvent.click(
      screen.getByRole("button", { name: "Add selected models" }),
    );
    expect(onPickMany).toHaveBeenCalledWith(["new-a", "new-b"]);
  });
});
