// Modified by the Gradus project, 2026.
import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import KnowledgeBaseDetail from "@/components/knowledge/KnowledgeBaseDetail";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/catalog";
import { initI18n } from "@/i18n/init";
import {
  DEFAULT_UPLOAD_POLICY,
  type KnowledgeBase,
} from "@/lib/knowledge-helpers";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

initI18n("en");

beforeEach(() => {
  invalidateKnowledgeCaches();
  HTMLElement.prototype.scrollTo = vi.fn();
  stubFetch((req) => {
    if (req.pathname.endsWith("/files")) {
      return jsonResponse({ files: [] });
    }
    return undefined;
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  invalidateKnowledgeCaches();
});

const kb = {
  name: "papers",
  is_default: false,
  status: "processing",
  statistics: { raw_documents: 1 },
  progress: {
    stage: "processing_documents",
    task_id: "kb_init_test",
    message: "Parsing textbook.pdf",
    progress_percent: 35,
  },
} as KnowledgeBase;

const actions = {
  onCreate: vi.fn(),
  onUpload: vi.fn(),
  onLinkFolder: vi.fn(),
  onUnlinkFolder: vi.fn(),
  onSyncFolder: vi.fn(),
  onReindex: vi.fn(),
  onRetry: vi.fn(),
  onSetDefault: vi.fn(),
  onDelete: vi.fn(),
  onClearHistory: vi.fn(),
};

it("shows live detailed logs on the default Files tab and keeps them visible when switching tabs", async () => {
  render(
    <KnowledgeBaseDetail
      kb={kb}
      task={{
        taskId: "kb_init_test",
        kind: "create",
        label: "Create papers",
        logs: ["Extracted 12 pages from textbook.pdf"],
        executing: true,
        error: null,
      }}
      history={[]}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      {...actions}
    />,
  );
  expect(await screen.findByText("Select a file to preview")).toBeVisible();
  expect(
    screen.getByText("Extracted 12 pages from textbook.pdf"),
  ).toBeVisible();
  expect(screen.getByRole("progressbar")).toHaveAttribute(
    "aria-valuenow",
    "35",
  );
  fireEvent.click(screen.getByRole("button", { name: "Index versions" }));
  expect(screen.getByText("No index versions yet.")).toBeVisible();
  expect(
    screen.getByText("Extracted 12 pages from textbook.pdf"),
  ).toBeVisible();
  expect(screen.getAllByRole("region", { name: "Process Logs" })).toHaveLength(
    1,
  );
});

it("shows current processing progress before its detailed log stream reconnects", async () => {
  render(
    <KnowledgeBaseDetail
      kb={kb}
      history={[]}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      {...actions}
    />,
  );
  expect(await screen.findByText("Select a file to preview")).toBeVisible();
  expect(screen.getByText("Parsing textbook.pdf")).toBeVisible();
  expect(screen.getByRole("region", { name: "Process Logs" })).toBeVisible();
});

it("does not show a log panel for an idle KB with no local task", async () => {
  render(
    <KnowledgeBaseDetail
      kb={{ ...kb, status: "ready" }}
      history={[]}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      {...actions}
    />,
  );
  expect(await screen.findByText("Select a file to preview")).toBeVisible();
  expect(screen.queryByRole("region", { name: "Process Logs" })).toBeNull();
});

it("tells the user a library on a retired engine must be rebuilt, and offers no retry", async () => {
  render(
    <KnowledgeBaseDetail
      kb={{
        name: "old-graph",
        status: "error",
        statistics: { raw_documents: 2, rag_provider: "lightrag", needs_reindex: true },
      } as KnowledgeBase}
      history={[]}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      {...actions}
    />,
  );
  const message =
    "The retrieval engine of this knowledge base is no longer supported. Create a new knowledge base and upload its files again.";
  expect((await screen.findAllByText(message)).length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: /Retry indexing/ })).toBeNull();
});
