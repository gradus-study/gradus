// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";

import {
  getFileExtension,
  isMarginNoteKb,
  kbCanReindex,
  kbCanUploadDocuments,
  kbDetailSections,
  kbIsUploadable,
  kbProvider,
  kbProviderRetired,
  providerUsesEmbeddingMetadata,
  resolveKnowledgeIndexFailure,
  taskFailureMessage,
  uploadPolicyForProvider,
  validateFiles,
  providerConnectionStatus,
  type KnowledgeBase,
} from "../lib/knowledge-helpers";

test("knowledge upload extension matching supports compound Docling suffixes", () => {
  const allowed = [".gz", ".tar.gz", ".xml", ".dclg.xml"];
  assert.equal(getFileExtension("BOOK.TAR.GZ", allowed), ".tar.gz");
  assert.equal(getFileExtension("document.DCLG.XML", allowed), ".dclg.xml");
  assert.equal(getFileExtension("plain.XML", allowed), ".xml");
});

test("embedding metadata requires a provider", () => {
  assert.equal(providerUsesEmbeddingMetadata(), false);
  assert.equal(providerUsesEmbeddingMetadata(""), false);
  assert.equal(providerUsesEmbeddingMetadata("cheap_first"), true);
});

test("supported providers preserve the parser upload policy", () => {
  const base = {
    extensions: [".pdf", ".pptx", ".txt"],
    accept: ".pdf,.pptx,.txt",
    max_file_size_bytes: 100,
  };
  assert.equal(uploadPolicyForProvider(base, "cheap_first"), base);
});

test("unbounded parser policy delegates unknown extensions", () => {
  const custom = new File(["payload"], "document.vendor-format");
  const result = validateFiles(
    [custom],
    {
      extensions: [],
      accept: "",
      max_file_size_bytes: 100,
      allow_any_extension: true,
    },
    ((key: string) => key) as never,
  );

  assert.deepEqual(result.validFiles, [custom]);
  assert.equal(result.invalidFiles.length, 0);
});

function kb(overrides: Partial<KnowledgeBase>): KnowledgeBase {
  return {
    name: "kb",
    status: "ready",
    statistics: { raw_documents: 1 },
    ...overrides,
  };
}

test("kbCanReindex allows failed knowledge bases with source files", () => {
  assert.equal(
    kbCanReindex(
      kb({
        status: "error",
        statistics: { raw_documents: 1, active_match: true },
      }),
    ),
    true,
  );
});

test("kbCanReindex keeps empty failed knowledge bases disabled", () => {
  assert.equal(
    kbCanReindex(
      kb({
        status: "error",
        statistics: { raw_documents: 0, active_match: false },
      }),
    ),
    false,
  );
});

test("kbCanReindex supports recovery and changing a healthy KB's model", () => {
  assert.equal(
    kbCanReindex(kb({ statistics: { raw_documents: 1, needs_reindex: true } })),
    true,
  );
  assert.equal(
    kbCanReindex(kb({ statistics: { raw_documents: 1, active_match: false } })),
    true,
  );
  assert.equal(
    kbCanReindex(kb({ statistics: { raw_documents: 1, active_match: true } })),
    false,
  );
  assert.equal(kbProvider(kb({})), "cheap_first");
});

test("a library on a retired engine cannot be uploaded to, re-indexed or retried", () => {
  // The backend keeps the stored engine name and marks the library for
  // re-indexing; a rebuild would be refused, so the page must not offer one.
  for (const provider of ["lightrag", "graphrag"]) {
    const retired = kb({
      statistics: { rag_provider: provider, raw_documents: 3, needs_reindex: true },
    });
    assert.equal(kbProviderRetired(retired), true);
    assert.equal(kbCanReindex(retired), false);
    assert.equal(kbIsUploadable(retired), false);
    const failed = { ...retired, status: "error" };
    assert.equal(kbCanReindex(failed), false);
    assert.equal(kbCanUploadDocuments(failed, false), false);
  }
  assert.equal(kbProviderRetired(kb({})), false);
  assert.equal(
    kbProviderRetired(kb({ statistics: { rag_provider: "lightrag-server" } })),
    false,
  );
});

test("resolveKnowledgeIndexFailure keeps the backend code, message and retry flag", () => {
  assert.deepEqual(
    resolveKnowledgeIndexFailure(
      kb({
        status: "error",
        progress: {
          stage: "error",
          error: "Indexing was interrupted.",
          error_code: "knowledge_task_interrupted",
          retryable: true,
        },
      }),
    ),
    {
      code: "knowledge_task_interrupted",
      message: "Indexing was interrupted.",
      retryable: true,
    },
  );
});

test("taskFailureMessage keeps trace details out of the primary error", () => {
  assert.equal(
    taskFailureMessage({
      detail: "Indexing failed.",
      details: "Traceback: sensitive internal diagnostics",
    }),
    "Indexing failed.",
  );
});

test("engine status follows the credential and install state", () => {
  // IMA holds one account credential pair.
  assert.equal(
    providerConnectionStatus({
      id: "ima",
      configured: false,
      requires_api_key: true,
    }),
    "needs_key",
  );
  assert.equal(
    providerConnectionStatus({
      id: "ima",
      configured: true,
      requires_api_key: true,
    }),
    "ready",
  );
  assert.equal(
    providerConnectionStatus({ id: "cheap_first", configured: true }),
    "ready",
  );
  assert.equal(
    providerConnectionStatus({
      id: "future-hosted",
      configured: false,
      requires_api_key: true,
    }),
    "needs_key",
  );
  assert.equal(
    providerConnectionStatus({ id: "future-local", configured: false }),
    "unavailable",
  );
  assert.equal(
    providerConnectionStatus({
      id: "lightrag-server",
      configured: true,
      setup_required: true,
    }),
    "needs_setup",
  );
});

test("a MarginNote library shows devices instead of files and index versions", () => {
  // It owns no raw documents and builds no index, so those three sections
  // would render empty against it; what it does have is the devices that
  // push objects into it.
  const marginNote: KnowledgeBase = {
    name: "MN4",
    metadata: { type: "marginnote4" },
  };
  assert.deepEqual(kbDetailSections(marginNote), ["devices", "settings"]);
  // Devices are managed by whoever may write to the library.
  assert.deepEqual(kbDetailSections({ ...marginNote, read_only: true }), [
    "settings",
  ]);
  assert.equal(isMarginNoteKb(marginNote), true);
  assert.equal(kbProvider(marginNote), "marginnote4");
});

test("an ordinary knowledge base has no devices section", () => {
  const indexed: KnowledgeBase = {
    name: "Papers",
    statistics: { rag_provider: "cheap_first" },
  };
  assert.deepEqual(kbDetailSections(indexed), [
    "files",
    "add",
    "folders",
    "github",
    "versions",
    "settings",
  ]);
  assert.equal(isMarginNoteKb(indexed), false);
});

test("a read-only knowledge base offers no section for adding material", () => {
  assert.deepEqual(kbDetailSections({ name: "Shared", read_only: true }), [
    "files",
    "versions",
    "settings",
  ]);
});

test("connected knowledge bases do not expose local source-folder controls", () => {
  assert.deepEqual(
    kbDetailSections({
      name: "Obsidian",
      metadata: { type: "obsidian", vault_path: "/notes" },
    }),
    ["files", "add", "github", "versions", "settings"],
  );
});
