// Modified by the Gradus project, 2026.
import React, { useEffect } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { SubagentSettingsEditor } from "@/components/settings/SubagentSettingsEditor";

const mocks = vi.hoisted(() => ({ fetch: vi.fn(), theme: vi.fn() }));
vi.mock("@/lib/api", () => ({
  apiUrl: (s: string) => s,
  apiFetch: (...args: unknown[]) => mocks.fetch(...args),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
const t = (key: string) => key;
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t, i18n: { language: "en" } }),
}));
vi.mock("@/lib/theme", async () => {
  const actual = await vi.importActual<typeof import("@/lib/theme")>("@/lib/theme");
  return {
    ...actual,
    setTheme: (...args: unknown[]) => mocks.theme(...args),
  };
});
vi.mock("@/context/AppShellContext", () => ({
  useAppShell: () => ({
    codeBlockTheme: "github",
    codeBlockShowLineNumbers: false,
    codeBlockWrapLongLines: false,
  }),
}));
vi.mock("@/lib/llm-options", () => ({ invalidateLLMOptionsCache: vi.fn() }));

let failPut = false;
let subagents: {
  consult_budget: number;
  backends: Record<string, Record<string, unknown>>;
};
const reply = (value: unknown, ok = true) => ({
  ok,
  status: ok ? 200 : 422,
  json: async () => value,
});

const OPENCODE_OPTIONS = {
  kind: "opencode",
  display_name: "opencode",
  available: true,
  version: "0.6",
  default_model: "",
  models: [
    {
      slug: "gpt-5.2-codestop",
      display_name: "GPT-5.2 Codestop",
      default_effort: "high",
      efforts: ["low", "medium", "high"],
    },
    {
      slug: "restored-model",
      display_name: "Restored Model",
      default_effort: "high",
      efforts: ["low", "medium", "high"],
    },
  ],
  efforts: ["low", "medium", "high"],
  allow_custom_model: true,
  synced_at: "",
  detail: "",
};

beforeEach(() => {
  failPut = false;
  subagents = { consult_budget: 5, backends: {} };
  mocks.fetch.mockReset();
  mocks.fetch.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (url === "/api/subagents/backends/options")
      return reply({ backends: [OPENCODE_OPTIONS] });
    if (url === "/api/subagents/settings") {
      if (method === "PUT") {
        if (failPut) return reply({ detail: "Subagent write failed" }, false);
        const body = JSON.parse(String(init?.body)) as {
          consult_budget?: number;
          backends?: Record<string, Record<string, unknown>>;
        };
        if (typeof body.consult_budget === "number")
          subagents.consult_budget = body.consult_budget;
        for (const [kind, cfg] of Object.entries(body.backends ?? {})) {
          subagents.backends[kind] = {
            ...(subagents.backends[kind] ?? {}),
            ...(cfg ?? {}),
          };
        }
      }
      return reply(subagents);
    }
    return reply({});
  });
});

function App() {
  return <SubagentSettingsEditor kind="opencode" />;
}

const puts = (endpoint: string) =>
  mocks.fetch.mock.calls.filter(
    ([url, init]) => url === endpoint && init?.method === "PUT",
  );

it("persists CLI-app dropdown edits immediately without draft toolbar and keeps them after reload", async () => {
  const view = render(<App />);
  const model = await screen.findByRole("combobox", { name: "Model" });
  await waitFor(() => expect(model).toHaveValue(""));
  expect(screen.queryByRole("button", { name: "Save draft" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Apply changes" })).toBeNull();

  fireEvent.change(model, { target: { value: "gpt-5.2-codestop" } });
  await waitFor(() => expect(puts("/api/subagents/settings")).toHaveLength(1));

  const body = JSON.parse(String(puts("/api/subagents/settings")[0][1]?.body));
  expect(body.backends.opencode).toMatchObject({
    model: "gpt-5.2-codestop",
  });
  expect(subagents.backends.opencode).toMatchObject({
    model: "gpt-5.2-codestop",
  });
  expect(screen.queryByText("Saved")).toBeNull();
  expect(screen.queryByText("Saving…")).toBeNull();

  view.unmount();
  render(<App />);
  const reloaded = await screen.findByRole("combobox", { name: "Model" });
  await waitFor(() => expect(reloaded).toHaveValue("gpt-5.2-codestop"));
});

it("reverts dropdown and shows inline error when subagent save fails", async () => {
  subagents.backends.opencode = { model: "restored-model" };
  render(<App />);
  const model = await screen.findByRole("combobox", { name: "Model" });
  await waitFor(() => expect(model).toHaveValue("restored-model"));

  failPut = true;
  fireEvent.change(model, { target: { value: "gpt-5.2-codestop" } });
  await screen.findByRole("alert");
  expect(model).toHaveValue("restored-model");
});
