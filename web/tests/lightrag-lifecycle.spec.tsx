// Modified by the Gradus project, 2026.
import React from "react";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import KbIndexVersionsSection from "@/components/knowledge/KbIndexVersionsSection";
import KbDocumentsSection from "@/components/knowledge/KbDocumentsSection";
import KnowledgeBaseDetail from "@/components/knowledge/KnowledgeBaseDetail";
import CreateKbModal from "@/components/knowledge/CreateKbModal";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/catalog";
import { initI18n } from "@/i18n/init";
import { invalidateClientCache } from "@/lib/client-cache";
import {
  DEFAULT_UPLOAD_POLICY,
  type KnowledgeBase,
} from "@/lib/knowledge-helpers";
import { invalidateLLMOptionsCache } from "@/lib/llm-options";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

initI18n("en");

const selection = {
  profile_id: "p",
  model_id: "model",
  reasoning_effort: "none",
};

function defaultLightRagConfig() {
  return {
    version: 2,
    llm_profile_id: "",
    llm_model_id: "",
    top_k: 20,
    max_concurrent_files: 1,
    entity_extract_max_gleaning: 1,
    role_models: {
      base: { ...selection },
      query: {
        mode: "model",
        selection: { profile_id: "p", model_id: "model" },
        max_async: 1,
        timeout: 60,
      },
      keyword: { mode: "inherit", max_async: 1, timeout: 60 },
      extract: { mode: "inherit", max_async: 1, timeout: 60 },
      vlm: { mode: "disabled", max_async: 1, timeout: 60 },
    },
  };
}

const llmOptions = [
  {
    ...selection,
    model_name: "Model one",
    model: "one",
    profile_name: "Provider",
    provider: "custom",
    is_active_default: true,
    supports_vision: true,
  },
];

const policy = {
  policy: "pinned",
  schema_version: 2,
  extract: {
    policy: "pinned",
    descriptor: {
      model: "Extract model",
      binding: "custom",
      reasoning_effort: "none",
    },
  },
  vlm: { mode: "disabled" as const },
};

const kb: KnowledgeBase = {
  name: "papers",
  status: "ready",
  metadata: { indexing_policy: policy },
  statistics: {
    rag_provider: "lightrag",
    raw_documents: 2,
    index_versions: [
      {
        version: "version-3",
        signature: "lightrag",
        provider: "lightrag",
        ready: true,
        embedding_model: "embedding-old",
        embedding_dim: 3,
        indexing_policy: policy,
      },
    ],
  },
};

const preview = (fingerprint: string, model = "embedding-current") => ({
  fingerprint,
  embedding: { model, dimension: 3 },
  indexing_policy: policy,
});

let currentConfig = defaultLightRagConfig();
let currentPreview = preview("first");
let fetchCalls: RecordedFetch[] = [];

beforeEach(() => {
  invalidateKnowledgeCaches();
  invalidateLLMOptionsCache();
  invalidateClientCache("");
  currentConfig = defaultLightRagConfig();
  currentPreview = preview("first");
  const stub = stubFetch((req) => {
    if (req.pathname.endsWith("/files")) {
      return jsonResponse({ files: [] });
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/lightrag/config") {
      return jsonResponse(structuredClone(currentConfig));
    }
    if (
      req.pathname ===
        "/api/knowledge-bases/rag-pipelines/lightrag/model-options" ||
      req.pathname === "/api/settings/llm-options"
    ) {
      return jsonResponse({
        active: selection,
        options: llmOptions,
      });
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/model-options") {
      return jsonResponse({
        embedding: {
          active: { profile_id: "embedding", model_id: "a" },
          options: ["a", "b"].map((model_id) => ({
            profile_id: "embedding",
            model_id,
            label: `Embedding ${model_id}`,
            profile_name: "Provider",
          })),
        },
      });
    }
    if (req.pathname.endsWith("/reindex-config")) {
      return jsonResponse(currentPreview);
    }
    if (req.pathname === "/api/knowledge-bases/list") {
      return jsonResponse({ knowledge_bases: [] });
    }
    if (req.pathname === "/api/knowledge-bases/rag-providers") {
      return jsonResponse({ providers: [] });
    }
    if (req.pathname === "/api/knowledge-bases/supported-file-types") {
      return jsonResponse({ detail: "use default upload policy" }, 500);
    }
    return undefined;
  });
  fetchCalls = stub.calls;
});

afterEach(() => {
  vi.unstubAllGlobals();
  invalidateKnowledgeCaches();
  invalidateLLMOptionsCache();
  invalidateClientCache("");
});

it("keeps Documents embedding and role provenance on the same bound historical version", async () => {
  const bound: KnowledgeBase = {
    ...kb,
    metadata: {
      ...kb.metadata,
      embedding_selection: { profile_id: "embedding", model_id: "a" },
      indexed_version: "version-3",
    },
    statistics: {
      ...kb.statistics,
      index_versions: [
        {
          ...kb.statistics!.index_versions![0],
          version: "version-4",
          embedding_model: "unrelated-newer",
        },
        ...kb.statistics!.index_versions!,
      ],
    },
  };
  render(
    <KbDocumentsSection
      kb={bound}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      history={[]}
      onClearHistory={() => {}}
      onUpload={async () => {}}
    />,
  );
  expect(await screen.findByText("embedding-old · 3d")).toBeInTheDocument();
  expect(screen.getByText(/Extract model/)).toBeInTheDocument();
  expect(screen.queryByText(/unrelated-newer/)).not.toBeInTheDocument();
});

it("shows version identifiers and embedding selection with read-only role confirmation, then requires reconfirmation after drift", async () => {
  const submit = vi
    .fn()
    .mockRejectedValueOnce(new Error("Default configuration changed"));
  render(<KbIndexVersionsSection kb={kb} onReindex={submit} />);
  expect(screen.getByText("version-3")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Re-index" }));
  const dialog = screen.getByRole("dialog");
  await within(dialog).findByText("embedding-current · 3d");
  expect(
    within(dialog).getByRole("combobox", { name: "Embedding model" }),
  ).toBeInTheDocument();
  currentPreview = preview("second", "embedding-new");
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Confirm rebuild" }),
  );
  await within(dialog).findByText("embedding-new · 3d");
  expect(submit).toHaveBeenCalledExactlyOnceWith("first", {
    profile_id: "embedding",
    model_id: "a",
  });
  expect(
    within(dialog).getByText("Default configuration changed"),
  ).toBeInTheDocument();
  submit.mockResolvedValue(undefined);
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Confirm rebuild" }),
  );
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
  );
  expect(submit).toHaveBeenLastCalledWith("second", {
    profile_id: "embedding",
    model_id: "a",
  });
});

it("refreshes confirmation when the selected embedding changes", async () => {
  const submit = vi.fn(async () => {});
  render(<KbIndexVersionsSection kb={kb} onReindex={submit} />);
  fireEvent.click(screen.getByRole("button", { name: "Re-index" }));
  const dialog = screen.getByRole("dialog");
  await within(dialog).findByText("embedding-current · 3d");
  currentPreview = preview("selected-b", "embedding-b");
  fireEvent.change(
    within(dialog).getByRole("combobox", { name: "Embedding model" }),
    {
      target: { value: JSON.stringify(["embedding", "b"]) },
    },
  );
  await within(dialog).findByText("embedding-b · 3d");
  const reindexCalls = fetchCalls.filter((c) =>
    c.pathname.endsWith("/reindex-config"),
  );
  const lastCall = reindexCalls.at(-1);
  expect(lastCall?.pathname).toBe("/api/knowledge-bases/papers/reindex-config");
  expect(JSON.parse(lastCall?.searchParams.get("embedding_model") ?? "null")).toEqual({
    profile_id: "embedding",
    model_id: "b",
  });
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Confirm rebuild" }),
  );
  await waitFor(() =>
    expect(submit).toHaveBeenCalledWith("selected-b", {
      profile_id: "embedding",
      model_id: "b",
    }),
  );
});

it("retains upstream embedding action but no role overrides for an empty knowledge base", () => {
  render(
    <KbIndexVersionsSection
      kb={{
        ...kb,
        statistics: {
          rag_provider: "lightrag",
          raw_documents: 0,
          index_versions: [],
        },
      }}
      onReindex={vi.fn()}
    />,
  );
  expect(
    screen.getByRole("button", { name: "Change model" }),
  ).toBeInTheDocument();
  expect(screen.queryByText("Index configuration")).not.toBeInTheDocument();
});

it("refreshes all four default roles on return from settings and creates without overrides", async () => {
  const create = vi.fn(async (_params: unknown) => {});
  render(
    <CreateKbModal
      isOpen
      onClose={vi.fn()}
      providers={[{ id: "lightrag", name: "LightRAG", description: "Graph" }]}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      onCreate={create}
      onConnectLinkedFolder={vi.fn()}
      onConnectObsidian={vi.fn()}
      onConnectLightRagServer={vi.fn()}
      onConnectWeKnora={vi.fn()}
      onConnectMarginNote4={vi.fn()}
      onConnectIma={vi.fn()}
    />,
  );
  await screen.findByText("QUERY: Model one · Auto");
  expect(screen.getByText("KEYWORD: Model one · none")).toBeInTheDocument();
  expect(screen.getByText("EXTRACT: Model one · none")).toBeInTheDocument();
  expect(screen.getByText("VLM: Disabled")).toBeInTheDocument();
  expect(
    screen.queryByText("Customize indexing models"),
  ).not.toBeInTheDocument();
  currentConfig.role_models.base.reasoning_effort = "high";
  fireEvent(window, new Event("focus"));
  await screen.findByText("EXTRACT: Model one · high");
  const name = screen.getByPlaceholderText("e.g. project-papers");
  fireEvent.change(name, { target: { value: "empty" } });
  fireEvent.click(screen.getByRole("button", { name: "Create" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  expect(create.mock.calls[0][0]).not.toHaveProperty("indexingLLM");
});

it.each(["header", "documents"])(
  "routes the %s LightRAG retry through refreshed rebuild confirmation",
  async (entry) => {
    const retry = vi.fn();
    const reindex = vi
      .fn()
      .mockRejectedValueOnce(new Error("Default configuration changed"));
    render(
      <KnowledgeBaseDetail
        kb={{ ...kb, status: "error" }}
        uploadPolicy={DEFAULT_UPLOAD_POLICY}
        history={[]}
        onCreate={vi.fn()}
        onUpload={vi.fn()}
        onLinkFolder={vi.fn()}
        onUnlinkFolder={vi.fn()}
        onSyncFolder={vi.fn()}
        onReindex={reindex}
        onRetry={retry}
        onSetDefault={vi.fn()}
        onDelete={vi.fn()}
        onClearHistory={vi.fn()}
      />,
    );
    if (entry === "documents")
      fireEvent.click(screen.getByRole("button", { name: "Add documents" }));
    const buttons = screen.getAllByRole("button", { name: "Review rebuild" });
    fireEvent.click(buttons[entry === "header" ? 0 : buttons.length - 1]);
    expect(retry).not.toHaveBeenCalled();
    expect(reindex).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Retry indexing" }));
    const dialog = screen.getByRole("dialog");
    await within(dialog).findByText("embedding-current · 3d");
    currentPreview = preview("retry-new", "embedding-new");
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Confirm rebuild" }),
    );
    await within(dialog).findByText("embedding-new · 3d");
    expect(reindex).toHaveBeenCalledExactlyOnceWith("papers", "first", {
      profile_id: "embedding",
      model_id: "a",
    });
    reindex.mockResolvedValue(undefined);
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Confirm rebuild" }),
    );
    await waitFor(() =>
      expect(reindex).toHaveBeenLastCalledWith("papers", "retry-new", {
        profile_id: "embedding",
        model_id: "a",
      }),
    );
    expect(retry).not.toHaveBeenCalled();
  },
);
