// Modified by the Gradus project, 2026.
import React from "react";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { Catalog } from "@/features/settings/store/SettingsStore";
import { TaskModelsWorkspace } from "@/components/settings/TaskModelsWorkspace";
import type { RegistryEdit } from "@/lib/provider-registry";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";
import { renderWithSettings } from "@/tests/helpers/settings-shell";

/** The server's registry endpoint, called with each edit the page saves. */
const registry = vi.fn<(edit: RegistryEdit) => void>();
vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (s: string, args?: Record<string, unknown>) => {
      const names: Record<string, string> = {};
      return (
        names[s] ??
        s.replace(/{{(\w+)}}/g, (_, name) => String(args?.[name] ?? name))
      );
    },
  }),
}));

function fixture(): Catalog {
  const services = Object.fromEntries(
    [
      "llm",
      "task",
      "embedding",
      "search",
      "tts",
      "stt",
    ].map((s) => [
      s,
      { active_profile_id: null, active_model_id: null, profiles: [] },
    ]),
  ) as unknown as Catalog["services"];
  services.llm = {
    active_profile_id: "chat",
    active_model_id: "big",
    profiles: [
      {
        id: "chat",
        name: "My account",
        binding: "custom",
        api_key: "***",
        base_url: "https://example.test/v1",
        api_version: "",
        models: [{ id: "big", name: "Big", model: "model-big" }],
      },
    ],
  };
  services.task = {
    mode: "profiles",
    active_profile_id: "cheap",
    active_model_id: "mini",
    profiles: [
      {
        id: "cheap",
        name: "Task account",
        binding: "custom",
        api_key: "***",
        base_url: "https://example.test/v1",
        api_version: "",
        models: [
          { id: "mini", name: "Mini", model: "model-mini" },
          { id: "nano", name: "Nano", model: "model-nano" },
        ],
      },
    ],
  };
  return { version: 1, connections: [], services };
}

let live: Catalog;
let calls: RecordedFetch[];
/** Open the page as an administrator, or as a learner who may not edit the shared catalog. */
function show({ catalogEditable = true } = {}) {
  ({ calls } = stubFetch((request) => {
    if (request.pathname === "/api/settings" && request.method === "GET") {
      return jsonResponse({
        ui: { theme: "light", language: "en" },
        ...(catalogEditable ? { catalog: live } : {}),
        connection_targets: [],
        task_kinds: [
          { id: "session_title", group: "chat" },
          { id: "session_summary", group: "chat" },
          { id: "mastery_goal_name", group: "mastery" },
        ],
      });
    }
    if (request.pathname === "/api/settings/apply/registry" && request.method === "POST") {
      registry(request.json() as RegistryEdit);
      return jsonResponse({ catalog: live });
    }
    return undefined;
  }));
  return renderWithSettings(<TaskModelsWorkspace />, calls);
}

beforeEach(() => {
  live = fixture();
  registry.mockReset();
});

it("names each task and shows what it is running on, pin or global", async () => {
  live.services.task.overrides = {
    session_title: {
      mode: "profiles",
      active_profile_id: "cheap",
      active_model_id: "nano",
    },
  };
  await show();

  // The global choice and one pinned task read their own values; a task with no
  // record of its own says so rather than echoing the global model's name.
  expect(screen.getByLabelText("Default")).toHaveValue("task:cheap:mini");
  expect(screen.getByLabelText("Conversation titles")).toHaveValue(
    "task:cheap:nano",
  );
  expect(screen.getByLabelText("Conversation summaries")).toHaveValue("global");
  expect(screen.getByLabelText("Mastery goal names")).toHaveValue("global");
});

it("offers the default as the leading option and saves a per-task pin immediately", async () => {
  await show();
  const select = screen.getByLabelText("Conversation titles");
  expect(
    within(select).getByRole("option", { name: "Follow default" }),
  ).toBeTruthy();

  fireEvent.change(select, { target: { value: "task:cheap:nano" } });
  await waitFor(() => expect(registry).toHaveBeenCalledTimes(1));
  expect(registry).toHaveBeenCalledWith({
    kind: "task_choice",
    task: {
      mode: "profiles",
      active_profile_id: "cheap",
      active_model_id: "nano",
      task_kind: "session_title",
    },
  });
  expect(screen.queryByText("Saved")).toBeNull();
  expect(screen.queryByText("Saving…")).toBeNull();

  // Following the global model is the absence of a pin, so clearing one is its
  // own edit rather than a fourth mode written into the row.
  fireEvent.change(screen.getByLabelText("Conversation titles"), {
    target: { value: "global" },
  });
  await waitFor(() => expect(registry).toHaveBeenCalledTimes(2));
  expect(registry).toHaveBeenLastCalledWith({
    kind: "task_choice",
    task: { mode: "global", task_kind: "session_title" },
  });

  // A chat model is pointed at by reference, so moving that model later moves
  // the task with it instead of stranding a copied pointer.
  fireEvent.change(screen.getByLabelText("Conversation summaries"), {
    target: { value: "llm:chat:big" },
  });
  await waitFor(() => expect(registry).toHaveBeenCalledTimes(3));
  expect(registry).toHaveBeenLastCalledWith({
    kind: "task_choice",
    task: {
      mode: "reference",
      selection: { profile_id: "chat", model_id: "big" },
      task_kind: "session_summary",
    },
  });
});

it("edits the global choice without naming a task, and can hand it back to the chat model", async () => {
  await show();
  fireEvent.change(screen.getByLabelText("Default"), {
    target: { value: "inherit" },
  });
  await waitFor(() => expect(registry).toHaveBeenCalledTimes(1));
  expect(registry).toHaveBeenCalledWith({
    kind: "task_choice",
    task: { mode: "inherit" },
  });
});

it("parks a pointer at a deleted model on the default instead of showing a blank select", async () => {
  live.services.task.overrides = {
    session_summary: {
      mode: "profiles",
      active_profile_id: "cheap",
      active_model_id: "deleted",
    },
  };
  await show();
  const select = screen.getByLabelText("Conversation summaries");
  expect(select).toHaveValue("global");
  expect(
    screen.getByRole("option", {
      name: "Selected model is unavailable — choose another",
    }),
  ).toBeDisabled();
  // Nothing is written until the reader picks: a stale pin is reported, not
  // silently rewritten by opening the page.
  expect(registry).not.toHaveBeenCalled();
});

it("tells a non-admin the page is read-only instead of offering selects that cannot save", async () => {
  await show({ catalogEditable: false });
  expect(
    screen.getByText("Only administrators can manage models."),
  ).toBeVisible();
  expect(screen.queryByLabelText("Default")).toBeNull();
});
