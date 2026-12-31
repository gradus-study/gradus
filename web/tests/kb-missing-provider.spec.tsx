// MIT-licensed project file (not derived from DeepTutor sources).
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import KbDocumentsSection from "@/components/knowledge/KbDocumentsSection";
import KbIndexVersionsSection from "@/components/knowledge/KbIndexVersionsSection";
import KbSettingsSection from "@/components/knowledge/KbSettingsSection";
import KnowledgeBaseDetail from "@/components/knowledge/KnowledgeBaseDetail";
import { knowledgeSourceIconId } from "@/components/knowledge/KnowledgeEngineIcon";
import KnowledgeHome from "@/components/knowledge/KnowledgeHome";
import { invalidateClientCache } from "@/core/client-cache";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/catalog";
import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import {
  DEFAULT_UPLOAD_POLICY,
  type KnowledgeBase,
} from "@/lib/knowledge-helpers";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

initI18n("en");

const kbMissingProvider: KnowledgeBase = {
  id: "user:kb:broken",
  name: "broken-kb",
  status: "ready",
  statistics: {
    raw_documents: 2,
    needs_reindex: true,
    index_versions: [],
  },
  metadata: {
    created_at: "2026-01-01T00:00:00Z",
    last_updated: "2026-01-02T00:00:00Z",
  },
};

async function flushEffects() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

beforeEach(() => {
  invalidateAuthStatusCache();
  invalidateKnowledgeCaches();
  invalidateClientCache("");
  HTMLElement.prototype.scrollTo = vi.fn();
  stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role: "user",
        user_id: "u1",
      });
    }
    if (req.pathname === "/api/settings/workspace/registrations") {
      return jsonResponse({ workspaces: [] });
    }
    if (req.pathname.endsWith("/files")) {
      return jsonResponse({ files: [] });
    }
    if (req.pathname.endsWith("/vector-status")) {
      return jsonResponse({
        kb_name: "broken-kb",
        state: "not_built",
        vector_count: 0,
        last_built_at: null,
        active_operation: null,
        last_error: null,
      });
    }
    if (req.pathname.endsWith("/indexing-run")) {
      return jsonResponse({ run: null });
    }
    return undefined;
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  invalidateAuthStatusCache();
  invalidateKnowledgeCaches();
  invalidateClientCache("");
});

it("knowledgeSourceIconId returns null when provider and source type are missing", () => {
  expect(knowledgeSourceIconId({})).toBeNull();
  expect(knowledgeSourceIconId({ provider: "   " })).toBeNull();
  expect(knowledgeSourceIconId({ provider: "library_search" })).toBe(
    "library_search",
  );
});

it("KnowledgeBaseDetail shows an error instead of defaulting to library_search when rag_provider is missing", async () => {
  render(
    <KnowledgeBaseDetail
      kb={kbMissingProvider}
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
  await flushEffects();

  expect(screen.getByRole("alert")).toHaveTextContent(
    "Missing retrieval engine",
  );
  expect(screen.queryByText(/library_search/i)).not.toBeInTheDocument();
});

it("KnowledgeBaseDetail hides external typed library entries and retry", async () => {
  const externalKb: KnowledgeBase = {
    ...kbMissingProvider,
    name: "external-kb",
    status: "error",
    metadata: { ...kbMissingProvider.metadata, type: "future_external" },
  };

  render(
    <KnowledgeBaseDetail
      kb={externalKb}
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
  await flushEffects();

  for (const label of [
    "Files",
    "Add documents",
    "GitHub",
    "Index versions",
    "Retry indexing",
  ]) {
    expect(screen.queryByRole("button", { name: label })).not.toBeInTheDocument();
  }
  expect(screen.getByRole("button", { name: "Settings" })).toBeInTheDocument();
});

it("KbSettingsSection shows an error instead of defaulting to library_search when rag_provider is missing", async () => {
  render(
    <KbSettingsSection
      kb={kbMissingProvider}
      onSetDefault={vi.fn()}
      onDelete={vi.fn()}
    />,
  );
  await flushEffects();

  expect(screen.getByRole("alert")).toHaveTextContent(
    "Missing retrieval engine",
  );
  expect(screen.queryByText(/library_search/i)).not.toBeInTheDocument();
});

it("KbDocumentsSection shows an error and blocks upload when rag_provider is missing", async () => {
  render(
    <KbDocumentsSection
      kb={kbMissingProvider}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      history={[]}
      onClearHistory={vi.fn()}
      onUpload={vi.fn()}
    />,
  );
  await flushEffects();

  expect(screen.getByRole("alert")).toHaveTextContent(
    "Missing retrieval engine",
  );
  expect(screen.getByRole("button", { name: "Upload" })).toBeDisabled();
  expect(screen.queryByText(/library_search/i)).not.toBeInTheDocument();
});

it("KbIndexVersionsSection shows an error and hides reindex when rag_provider is missing", () => {
  render(
    <KbIndexVersionsSection kb={kbMissingProvider} onReindex={vi.fn()} />,
  );

  expect(screen.getByRole("alert")).toHaveTextContent(
    "Missing retrieval engine",
  );
  expect(
    screen.queryByRole("button", { name: "Re-index" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText(/library_search/i)).not.toBeInTheDocument();
});

it("KnowledgeHome shows an error badge instead of defaulting to library_search when rag_provider is missing", () => {
  render(
    <KnowledgeHome
      kbs={[kbMissingProvider]}
      providers={[
        {
          id: "library_search",
          name: "Library search",
          description: "Local search",
          configured: true,
        },
      ]}
      onOpenKb={vi.fn()}
      onOpenEngine={vi.fn()}
      onCreate={vi.fn()}
      activeSection="knowledge-bases"
      onSectionChange={vi.fn()}
    />,
  );

  expect(screen.getByRole("alert")).toHaveTextContent(
    "Missing retrieval engine",
  );
  expect(screen.queryByText(/library_search/i)).not.toBeInTheDocument();
  expect(screen.queryByText("Library search")).not.toBeInTheDocument();
});

it("KnowledgeHome handles a malformed non-string rag_provider alongside a healthy KB without crashing", () => {
  const malformedKb: KnowledgeBase = {
    id: "user:kb:malformed",
    name: "malformed-kb",
    status: "ready",
    statistics: {
      raw_documents: 1,
      rag_provider: 42 as unknown as string,
    },
    metadata: {
      rag_provider: {} as unknown as string,
    },
  };
  const healthyKb: KnowledgeBase = {
    id: "user:kb:healthy",
    name: "healthy-kb",
    status: "ready",
    statistics: {
      raw_documents: 3,
      rag_provider: "library_search",
    },
  };

  render(
    <KnowledgeHome
      kbs={[malformedKb, healthyKb]}
      providers={[
        {
          id: "library_search",
          name: "Library search",
          description: "Local search",
          configured: true,
        },
      ]}
      onOpenKb={vi.fn()}
      onOpenEngine={vi.fn()}
      onCreate={vi.fn()}
      activeSection="knowledge-bases"
      onSectionChange={vi.fn()}
    />,
  );

  expect(screen.getByText("malformed-kb")).toBeInTheDocument();
  expect(screen.getByText("healthy-kb")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Missing retrieval engine",
  );
  expect(screen.getByText("Library search")).toBeInTheDocument();
});

it("KnowledgeHome keeps the missing-engine error off libraries the server could not open", () => {
  const unavailable: KnowledgeBase = {
    id: "user:kb:gone",
    name: "gone-kb",
    status: "unavailable",
    available: false,
    statistics: {},
  };
  const failedToLoad: KnowledgeBase = {
    id: "admin:kb:broken-assigned",
    name: "broken-assigned",
    status: "error",
    statistics: {},
  };
  render(
    <KnowledgeHome
      kbs={[unavailable, failedToLoad]}
      providers={[]}
      onOpenKb={vi.fn()}
      onOpenEngine={vi.fn()}
      onCreate={vi.fn()}
      activeSection="knowledge-bases"
      onSectionChange={vi.fn()}
    />,
  );

  expect(screen.getByText("gone-kb")).toBeInTheDocument();
  expect(screen.getByText("broken-assigned")).toBeInTheDocument();
  expect(screen.queryByText("Missing retrieval engine")).not.toBeInTheDocument();
  expect(screen.queryByText(/library_search/i)).not.toBeInTheDocument();
});
