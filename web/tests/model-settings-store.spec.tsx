// Modified by the Gradus project, 2026.
import React, { useEffect } from "react";
import { act, render, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import {
  SettingsProvider,
  defaultCatalog,
  useSettings,
  type Catalog,
} from "@/features/settings/store/SettingsStore";
import { modelTestFingerprint, modelTestKey } from "@/lib/model-settings";

const mocks = vi.hoisted(() => ({
  fetch: vi.fn(),
  router: { push: vi.fn() },
}));
vi.mock("@/lib/api", () => ({
  apiUrl: (url: string) => url,
  apiFetch: (...args: unknown[]) => mocks.fetch(...args),
}));
vi.mock("next/navigation", () => ({ useRouter: () => mocks.router }));
function translate(key: string, args?: Record<string, unknown>) {
  return key.replace(/\{\{(\w+)\}\}/g, (_, name) => String(args?.[name] ?? name));
}
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: translate }),
}));
const shell = {
  codeBlockTheme: "github",
  codeBlockShowLineNumbers: true,
  codeBlockWrapLongLines: false,
  setCodeBlockTheme: vi.fn(),
  setCodeBlockShowLineNumbers: vi.fn(),
  setCodeBlockWrapLongLines: vi.fn(),
};
vi.mock("@/context/AppShellContext", () => ({ useAppShell: () => shell }));
vi.mock("@/lib/llm-options", () => ({
  invalidateLLMOptionsCache: vi.fn(),
}));

let settings: ReturnType<typeof useSettings>;
function Capture() {
  const value = useSettings();
  useEffect(() => {
    settings = value;
  }, [value]);
  return null;
}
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
function fixture(): Catalog {
  const catalog = defaultCatalog();
  for (const service of ["llm", "task"] as const) {
    catalog.services[service] = {
      active_profile_id: `${service}-first`,
      active_model_id: `${service}-first-model`,
      profiles: ["first", "second"].map((name) => ({
        id: `${service}-${name}`,
        name,
        binding: "custom",
        base_url: "https://example.invalid/v1",
        api_key: "test-key",
        api_version: "",
        models: [
          {
            id: `${service}-${name}-model`,
            name,
            model: `${service}-${name}-model`,
          },
        ],
      })),
    };
  }
  return catalog;
}
function reply(payload: unknown, ok = true) {
  return { ok, status: ok ? 200 : 500, json: async () => payload };
}
let live: Catalog;
beforeEach(() => {
  live = fixture();
  vi.stubGlobal("EventSource", Stream);
  mocks.fetch.mockImplementation(async (url: string) => {
    if (url === "/api/settings")
      return reply({
        catalog: live,
        ui: { theme: "snow", language: "en" },
      });
    if (url.includes("/start")) return reply({ run_id: "run-one" });
    return reply({});
  });
});
async function mount() {
  render(
    <SettingsProvider>
      <Capture />
    </SettingsProvider>,
  );
  await waitFor(() => expect(settings.catalogEditable).toBe(true));
}

it("probes the addressed task model without activating it, and ignores late events", async () => {
  await mount();
  await act(async () =>
    settings.runDetailedTest("task", {
      profileId: "task-second",
      modelId: "task-second-model",
    }),
  );
  const [, options] = mocks.fetch.mock.calls.find(([url]) =>
    String(url).includes("tests/task/start"),
  )!;
  const sent = JSON.parse(options.body).catalog;
  expect(sent.services.task.mode).toBe("profiles");
  expect(sent.services.task.active_model_id).toBe("task-second-model");
  expect(settings.catalog.services.task.active_model_id).toBe(
    "task-first-model",
  );
  act(() => {
    Stream.latest.emit({
      type: "context_window",
      context_window: 128000,
      source: "metadata",
    });
    Stream.latest.emit({ type: "completed", message: "OK", catalog: live });
    Stream.latest.emit({ type: "failed", message: "Late stale event" });
  });
  const key = modelTestKey("task", "task-second", "task-second-model");
  expect(settings.modelTests[key].state).toBe("success");
  expect(settings.modelTests[key].fingerprint).toBe(
    modelTestFingerprint(
      settings.catalog,
      "task",
      "task-second",
      "task-second-model",
    ),
  );
  expect(
    settings.catalog.services.task.profiles[1].models[0].context_window,
  ).toBeUndefined();
  expect(settings.testRunning).toBeNull();
  expect(Stream.latest.close).toHaveBeenCalledOnce();
});

it("saving rebases a successful test onto masked credentials returned by the server", async () => {
  await mount();
  await act(async () =>
    settings.runDetailedTest("llm", {
      profileId: "llm-first",
      modelId: "llm-first-model",
    }),
  );
  act(() => Stream.latest.emit({ type: "completed", message: "OK" }));
  const masked = structuredClone(live);
  masked.services.llm.profiles[0].api_key = "***";
  mocks.fetch.mockResolvedValueOnce(reply({ catalog: masked }));
  await act(async () => {
    const result = await settings.saveRegistryWithStatus({
      kind: "provider",
      ref: { service: "llm", profile_id: "llm-first" },
      fields: {
        api_key: "new-secret",
      },
    });
    expect(result).toEqual({ ok: true, message: null });
  });
  expect(settings.catalog.services.llm.profiles[0].api_key).toBe("***");
  const key = modelTestKey("llm", "llm-first", "llm-first-model");
  expect(settings.modelTests[key].fingerprint).toBe(
    modelTestFingerprint(
      settings.catalog,
      "llm",
      "llm-first",
      "llm-first-model",
    ),
  );
});

it("a failed registry save leaves catalog intact and returns an error message", async () => {
  await mount();
  const before = structuredClone(settings.catalog);
  mocks.fetch.mockResolvedValueOnce(
    reply({ detail: "Cannot write settings" }, false),
  );
  let result = { ok: true, message: null as string | null };
  await act(async () => {
    result = await settings.saveRegistryWithStatus({
      kind: "provider",
      ref: { service: "llm", profile_id: "llm-first" },
      fields: {
        api_key: "unsaved-new-key",
      },
    });
  });
  expect(result.ok).toBe(false);
  expect(result.message).toContain("Cannot write settings");
  expect(settings.catalog).toEqual(before);
});

it("saving credentials for a retained task provider preserves chat inheritance", async () => {
  live.services.task.mode = "inherit";
  await mount();
  mocks.fetch.mockResolvedValueOnce(reply({ catalog: live }));
  await act(async () => {
    await settings.saveRegistryWithStatus({
      kind: "provider",
      ref: { service: "task", profile_id: "task-first" },
      fields: {
        name: "Renamed task provider",
      },
    });
  });
  const [, options] = mocks.fetch.mock.calls.find(
    ([url]) => url === "/api/settings/apply/registry",
  )!;
  expect(JSON.parse(options.body).kind).toBe("provider");
  expect(settings.catalog.services.task.mode).toBe("inherit");
});
