// Modified by the Gradus project, 2026.
import React, { useEffect } from "react";
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import {
  SettingsProvider,
  defaultCatalog,
  useSettings,
  type Catalog,
} from "@/features/settings/store/SettingsStore";
import { modelTestFingerprint, modelTestKey } from "@/lib/model-settings";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const mocks = vi.hoisted(() => ({
  router: { push: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => mocks.router }));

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

let live: Catalog;
let nextRegistryReply: (() => Response) | null = null;
let fetchControl: ReturnType<typeof stubFetch>;

beforeEach(() => {
  live = fixture();
  nextRegistryReply = null;
  vi.stubGlobal("EventSource", Stream);
  fetchControl = stubFetch((request) => {
    if (request.pathname === "/api/settings" && request.method === "GET") {
      return jsonResponse({
        catalog: live,
        ui: { theme: "snow", language: "en" },
      });
    }
    if (request.pathname === "/api/settings/apply/registry" && nextRegistryReply) {
      const reply = nextRegistryReply;
      nextRegistryReply = null;
      return reply();
    }
    if (request.pathname.includes("/start")) {
      return jsonResponse({ run_id: "run-one" });
    }
    return undefined;
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function mount() {
  render(
    <AppShellTestProvider
      value={{
        codeBlockTheme: "github",
        codeBlockShowLineNumbers: true,
        codeBlockWrapLongLines: false,
      }}
    >
      <SettingsProvider>
        <Capture />
      </SettingsProvider>
    </AppShellTestProvider>,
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
  const startCall = fetchControl.calls.find((c) =>
    c.pathname.includes("tests/task/start"),
  )!;
  const sent = (startCall.json() as { catalog: Catalog }).catalog;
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
  nextRegistryReply = () => jsonResponse({ catalog: masked });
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
  nextRegistryReply = () => jsonResponse({ detail: "Cannot write settings" }, 500);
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
  nextRegistryReply = () => jsonResponse({ catalog: live });
  await act(async () => {
    await settings.saveRegistryWithStatus({
      kind: "provider",
      ref: { service: "task", profile_id: "task-first" },
      fields: {
        name: "Renamed task provider",
      },
    });
  });
  const applyCall = fetchControl.calls.find(
    (c) => c.pathname === "/api/settings/apply/registry",
  )!;
  expect((applyCall.json() as { kind: string }).kind).toBe("provider");
  expect(settings.catalog.services.task.mode).toBe("inherit");
});
