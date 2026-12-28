// Modified by the Gradus project, 2026.
import React from "react";
import {
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useEmbeddingModels } from "@/hooks/useEmbeddingModels";
import EmbeddingModelUsage from "@/components/settings/EmbeddingModelUsage";
import {
  createKnowledgeBase,
  reindexKnowledgeBase,
} from "@/features/knowledge/api/client";

const fixtures = vi.hoisted(() => ({
  models: vi.fn(),
  usage: vi.fn(),
  fetch: vi.fn(),
  t: (key: string) => key,
}));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: fixtures.t }) }));
vi.mock("@/features/knowledge/api/engines", () => ({
  getEngineModelOptions: fixtures.models,
  getEmbeddingUsage: fixtures.usage,
}));
vi.mock("@/core/http/client", () => ({
  apiFetch: (...args: unknown[]) => fixtures.fetch(...args),
  apiUrl: (url: string) => url,
}));

const a = { profile_id: "provider", model_id: "a" };
const b = { profile_id: "provider", model_id: "b" };
beforeEach(() => {
  fixtures.models.mockReset().mockResolvedValue({
    embedding: {
      active: b,
      options: [a, b].map((selection) => ({
        ...selection,
        label: `Model ${selection.model_id}`,
        model: selection.model_id,
        profile_name: "Provider",
        detail: "2d",
      })),
    },
  });
  fixtures.fetch
    .mockReset()
    .mockResolvedValue({
      ok: true,
      json: async () => ({ task_id: "task" }),
    });
  fixtures.usage.mockReset();
});
afterEach(cleanup);

it("selects a KB's original model even when the global default changed", async () => {
  const { result } = renderHook(() => useEmbeddingModels(a));
  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(result.current.selection).toMatchObject(a);
});

it("does not silently select the default after a bound model was deleted", async () => {
  const { result } = renderHook(() =>
    useEmbeddingModels({ ...a, model_id: "deleted" }),
  );
  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(result.current.selection).toBeNull();
});

it("lists affected knowledge bases and explains that deletion preserves their data", async () => {
  fixtures.usage.mockResolvedValue([
    { ...a, name: "Physics", workspace_name: "Study" },
    { ...b, name: "Hidden other model", workspace_name: "" },
  ]);
  render(<EmbeddingModelUsage profileId={a.profile_id} modelId={a.model_id} />);
  await screen.findByText("Physics · Study");
  expect(screen.queryByText("Hidden other model")).toBeNull();
  expect(screen.getByText(/Deleting this model is allowed/)).toBeVisible();
});

it("sends model IDs on create and re-indexes without a body", async () => {
  await createKnowledgeBase({
    name: "notes",
    provider: "library_search",
    files: [],
    embeddingModel: a,
  });
  await reindexKnowledgeBase("notes");
  expect(fixtures.fetch).toHaveBeenCalledTimes(2);
  const [create, reindex] = fixtures.fetch.mock.calls;
  expect(JSON.parse(create[1].body.get("embedding_model"))).toEqual(a);
  expect(reindex[0]).toBe("/api/knowledge-bases/notes/reindex");
  expect(reindex[1]).toEqual({ method: "POST" });
});

it("recovers usage after retry and clears the previous model's error", async () => {
  fixtures.usage
    .mockRejectedValueOnce(new Error("unavailable"))
    .mockResolvedValue([]);
  const view = render(<EmbeddingModelUsage profileId="p" modelId="a" />);
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await screen.findByText("No knowledge bases use this model.");
  expect(screen.queryByRole("alert")).toBeNull();
  fixtures.usage.mockRejectedValueOnce(new Error("unavailable"));
  view.rerender(<EmbeddingModelUsage profileId="p" modelId="b" />);
  await screen.findByRole("alert");
  view.rerender(<EmbeddingModelUsage profileId="p" modelId="c" />);
  await screen.findByText("No knowledge bases use this model.");
  expect(screen.queryByRole("alert")).toBeNull();
});
