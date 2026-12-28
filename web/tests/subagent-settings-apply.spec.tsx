// Modified by the Gradus project, 2026.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it } from "vitest";
import { initI18n } from "@/i18n/init";
import { invalidateClientCache } from "@/core/client-cache";
import { SubagentSettingsEditor } from "@/components/settings/SubagentSettingsEditor";
import {
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

let failPut = false;
let subagents: {
  consult_budget: number;
  backends: Record<string, Record<string, unknown>>;
};
let calls: RecordedFetch[] = [];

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
  invalidateClientCache("subagents:");
  failPut = false;
  subagents = { consult_budget: 5, backends: {} };
  ({ calls } = stubFetch((req) => {
    if (req.pathname === "/api/subagents/backends/options") {
      return jsonResponse({ backends: [OPENCODE_OPTIONS] });
    }
    if (req.pathname === "/api/subagents/settings") {
      if (req.method === "PUT") {
        if (failPut) {
          return jsonResponse({ detail: "Subagent write failed" }, 422);
        }
        const body = req.json() as {
          consult_budget?: number;
          backends?: Record<string, Record<string, unknown>>;
        };
        if (typeof body.consult_budget === "number") {
          subagents.consult_budget = body.consult_budget;
        }
        for (const [kind, cfg] of Object.entries(body.backends ?? {})) {
          subagents.backends[kind] = {
            ...(subagents.backends[kind] ?? {}),
            ...(cfg ?? {}),
          };
        }
      }
      return jsonResponse(subagents);
    }
    return undefined;
  }));
});

function App() {
  return <SubagentSettingsEditor kind="opencode" />;
}

const puts = (endpoint: string) =>
  calls.filter((c) => c.pathname === endpoint && c.method === "PUT");

it("persists CLI-app dropdown edits immediately without draft toolbar and keeps them after reload", async () => {
  const view = render(<App />);
  const model = await screen.findByRole("combobox", { name: "Model" });
  await waitFor(() => expect(model).toHaveValue(""));
  expect(screen.queryByRole("button", { name: "Save draft" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Apply changes" })).toBeNull();

  fireEvent.change(model, { target: { value: "gpt-5.2-codestop" } });
  await waitFor(() => expect(puts("/api/subagents/settings")).toHaveLength(1));

  const body = puts("/api/subagents/settings")[0].json() as {
    backends: Record<string, Record<string, unknown>>;
  };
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
