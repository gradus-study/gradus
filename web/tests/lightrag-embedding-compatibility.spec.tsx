// Modified by the Gradus project, 2026.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import KnowledgeBaseDetail from "@/components/knowledge/KnowledgeBaseDetail";
import KbIndexVersionsSection from "@/components/knowledge/KbIndexVersionsSection";
import KnowledgeHome from "@/components/knowledge/KnowledgeHome";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/catalog";
import { initI18n } from "@/i18n/init";
import { invalidateClientCache } from "@/lib/client-cache";
import {
  DEFAULT_UPLOAD_POLICY,
  kbCanUploadDocuments,
  type KnowledgeBase,
} from "@/lib/knowledge-helpers";
import { invalidateLLMOptionsCache } from "@/lib/llm-options";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("next/dynamic", () => ({ default: () => () => null }));

initI18n("en");

beforeEach(() => {
  invalidateKnowledgeCaches();
  invalidateLLMOptionsCache();
  invalidateClientCache("");
  stubFetch((req) => {
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/lightrag/config") {
      return jsonResponse({ llm_profile_id: "", llm_model_id: "" });
    }
    if (
      req.pathname === "/api/settings/llm-options" ||
      req.pathname ===
        "/api/knowledge-bases/rag-pipelines/lightrag/model-options"
    ) {
      return jsonResponse({ active: null, options: [] });
    }
    if (req.pathname.endsWith("/files")) {
      return jsonResponse({
        files: [
          {
            name: "paper.txt",
            type: "file",
            size: 12,
            mime_type: "text/plain",
          },
        ],
      });
    }
    return undefined;
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  invalidateKnowledgeCaches();
  invalidateLLMOptionsCache();
  invalidateClientCache("");
});

const kb: KnowledgeBase = {
  name: "papers",
  status: "ready",
  metadata: {
    indexing_policy: { policy: "pinned" },
    embedding_mismatch: true,
    indexed_embedding_model: "original-model",
    indexed_embedding_dim: 3,
    current_embedding_model: "current-model",
    current_embedding_dim: 3,
  },
  statistics: {
    rag_provider: "lightrag",
    raw_documents: 1,
    index_versions: [
      { version: "version-1", provider: "lightrag", ready: true },
    ],
  },
};

it("omits mismatch warnings from list cards", () => {
  render(
    <KnowledgeHome
      kbs={[kb]}
      providers={[]}
      onOpenKb={vi.fn()}
      onOpenEngine={vi.fn()}
      onOpenSource={vi.fn()}
      onCreate={vi.fn()}
      activeSection="knowledge-bases"
      onSectionChange={vi.fn()}
    />,
  );
  expect(
    screen.queryByText(/Restore the original configuration/),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(/Index embedding.*original-model/),
  ).not.toBeInTheDocument();
});

it("shows detail guidance while files and downloads remain accessible", async () => {
  render(
    <KnowledgeBaseDetail
      kb={kb}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      history={[]}
      onCreate={vi.fn()}
      onUpload={vi.fn()}
      onLinkFolder={vi.fn()}
      onUnlinkFolder={vi.fn()}
      onSyncFolder={vi.fn()}
      onReindex={vi.fn()}
      onRetry={vi.fn()}
      onSetDefault={vi.fn()}
      onDelete={vi.fn()}
      onClearHistory={vi.fn()}
    />,
  );
  expect(
    screen.getByText(/Restore the original configuration/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Index embedding.*original-model/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Current embedding.*current-model/),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Files" }));
  fireEvent.click(await screen.findByText("paper.txt"));
  expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute(
    "href",
    expect.stringContaining("/knowledge-bases/papers/files/paper.txt"),
  );
});

it("keeps version guidance visible alongside a failed rebuild", async () => {
  await act(async () => {
    render(
      <KbIndexVersionsSection
        kb={{ ...kb, status: "error" }}
        onReindex={vi.fn()}
      />,
    );
  });
  expect(
    screen.getByText(/Restore the original configuration/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Index embedding.*original-model/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Current embedding.*current-model/),
  ).toBeInTheDocument();
});

it("shows the recorded bound version rather than a newer unbound publication", async () => {
  await act(async () => {
    render(
      <KbIndexVersionsSection
        kb={{
          ...kb,
          metadata: {
            ...kb.metadata,
            embedding_selection: { profile_id: "p", model_id: "a" },
            indexed_version: "version-1",
          },
          statistics: {
            ...kb.statistics,
            index_versions: [
              {
                version: "version-2",
                provider: "lightrag",
                ready: true,
                indexing_policy: {
                  policy: "pinned",
                  descriptor: { model: "Newer model" },
                },
              },
              {
                version: "version-1",
                provider: "lightrag",
                ready: true,
                indexing_policy: {
                  policy: "pinned",
                  descriptor: { model: "Bound model" },
                },
              },
            ],
          },
        }}
        onReindex={vi.fn()}
      />,
    );
  });
  const boundRow = screen.getByText("version-1").closest("li");
  const newerRow = screen.getByText("version-2").closest("li");
  const boundTrigger = boundRow?.querySelector<HTMLElement>(
    '[role="img"][aria-label="Active version"]',
  );
  const newerTrigger = newerRow?.querySelector<HTMLElement>(
    '[role="img"][aria-label="Inactive version"]',
  );
  expect(boundTrigger?.tabIndex).toBe(0);
  expect(newerTrigger?.tabIndex).toBe(0);
  expect(
    document.getElementById(boundTrigger?.getAttribute("aria-describedby") ?? ""),
  ).toHaveTextContent("Active version");
  expect(
    document.getElementById(newerTrigger?.getAttribute("aria-describedby") ?? ""),
  ).toHaveTextContent("Inactive version");
  fireEvent.focus(boundTrigger!);
  await waitFor(() =>
    expect(
      document.body.querySelector('[role="tooltip"].fixed'),
    ).toHaveTextContent("Active version"),
  );
});

it.each(["ready", "error"])(
  "blocks incompatible appends in %s state and restores them",
  (status) => {
    expect(kbCanUploadDocuments({ ...kb, status }, false)).toBe(false);
    expect(
      kbCanUploadDocuments(
        {
          ...kb,
          status,
          metadata: { ...kb.metadata, embedding_mismatch: false },
        },
        false,
      ),
    ).toBe(true);
  },
);
