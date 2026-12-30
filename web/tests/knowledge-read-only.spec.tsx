// MIT-licensed project file (not derived from DeepTutor sources).
import { act, createEvent, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import KbDocumentList from "@/components/knowledge/KbDocumentList";
import KbGitHubSourcesSection from "@/components/knowledge/KbGitHubSourcesSection";
import KbSettingsSection from "@/components/knowledge/KbSettingsSection";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/catalog";
import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateClientCache } from "@/core/client-cache";
import type { KnowledgeBase } from "@/lib/knowledge-helpers";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";

initI18n("en");

const SET_DEFAULT = "Set as default";
const DELETE = "Delete knowledge base";

let isAdmin = false;
let fetchCalls: RecordedFetch[] = [];

beforeEach(() => {
  isAdmin = false;
  invalidateAuthStatusCache();
  invalidateKnowledgeCaches();
  invalidateClientCache("");
  const stub = stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role: isAdmin ? "admin" : "user",
        user_id: "u1",
      });
    }
    if (req.pathname === "/api/settings/workspace/registrations") {
      return jsonResponse({ workspaces: [] });
    }
    if (req.pathname.endsWith("/files") && req.method === "GET") {
      return jsonResponse({
        files: [
          { name: "old", type: "folder" },
          { name: "unit", type: "folder" },
          { document_id: "doc-notes-1", name: "old/notes.txt", type: "file", size: 1 },
        ],
      });
    }
    if (req.pathname.endsWith("/files/move") && req.method === "POST") {
      return jsonResponse({ document_id: "doc-notes-1", path: "unit/notes.txt" });
    }
    if (req.pathname.endsWith("/github-sources") && req.method === "GET") {
      return jsonResponse([{ id: "s", repo: "a/b", branch: "main" }]);
    }
    if (req.pathname.endsWith("/sync-github") && req.method === "POST") {
      return jsonResponse({
        results: [
          { repo: "a/b", ok: true, files_kept: ["guide.md"] },
          { repo: "a/c", ok: true, files_kept: ["b.md"] },
        ],
      });
    }
    return undefined;
  });
  fetchCalls = stub.calls;
});

afterEach(() => {
  vi.unstubAllGlobals();
  invalidateAuthStatusCache();
  invalidateKnowledgeCaches();
  invalidateClientCache("");
});

it.each([true, false])("offers file changes only to a writer (read-only: %s)", async (readOnly) => {
  render(
    <KbDocumentList
      kbName="account:u-2:kb:notes"
      selectedFile={null}
      onSelect={vi.fn()}
      collapsed={false}
      onToggleCollapsed={vi.fn()}
      readOnly={readOnly}
    />,
  );
  await screen.findByRole("button", { name: "old/notes.txt" });
  for (const name of ["Delete file", "Move to…", "New folder"]) {
    expect(screen.queryAllByRole("button", { name })).toHaveLength(readOnly ? 0 : 1);
  }

  // The folder and the list around it both take drops from a writer.
  const folder = screen.getByText("unit").closest("div")!;
  for (const target of [folder, folder.closest("ul")!.parentElement!]) {
    const over = createEvent.dragOver(target);
    fireEvent(target, over);
    expect(over.defaultPrevented).toBe(!readOnly);
    await act(async () => {
      fireEvent.drop(target, { dataTransfer: { getData: () => "doc-notes-1" } });
    });
  }
  const moveCalls = fetchCalls
    .filter((c) => c.pathname.endsWith("/files/move") && c.method === "POST")
    .map((c) => {
      const body = c.json() as { document_id: string; dest_folder: string };
      return [body.document_id, body.dest_folder];
    });
  const moves = ["unit", ""].map((folder) => ["doc-notes-1", folder]);
  expect(moveCalls).toEqual(readOnly ? [] : moves);
});

it("moves and deletes a selected document by its stable id", async () => {
  const onSelect = vi.fn();
  render(
    <KbDocumentList
      kbName="account:u-2:kb:notes"
      selectedFile="doc-notes-1"
      onSelect={onSelect}
      collapsed={false}
      onToggleCollapsed={vi.fn()}
    />,
  );
  const file = await screen.findByRole("button", { name: "old/notes.txt" });
  fireEvent.click(file);
  expect(onSelect).toHaveBeenCalledWith(
    expect.objectContaining({ document_id: "doc-notes-1", name: "old/notes.txt" }),
  );

  const row = file.parentElement;
  if (!row) throw new Error("The document button must be inside its draggable row");
  fireEvent.dragStart(row, { dataTransfer: { setData: vi.fn() } });
  fireEvent.dragEnd(row);
  fireEvent.click(screen.getByRole("button", { name: "Move to…" }));
  fireEvent.click(screen.getByRole("button", { name: "/ Root" }));
  await waitFor(() =>
    expect(
      fetchCalls.some(
        (call) =>
          call.pathname.endsWith("/files/move") &&
          call.method === "POST" &&
          (call.json() as { document_id: string }).document_id === "doc-notes-1",
      ),
    ).toBe(true),
  );

  fireEvent.click(await screen.findByRole("button", { name: "Move to…" }));
  fireEvent.click(screen.getByRole("button", { name: "unit" }));
  await waitFor(() =>
    expect(
      fetchCalls.some(
        (call) =>
          call.pathname.endsWith("/files/move") &&
          (call.json() as { dest_folder: string }).dest_folder === "unit",
      ),
    ).toBe(true),
  );

  fireEvent.click(screen.getByRole("button", { name: "Delete file" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
  await waitFor(() =>
    expect(
      fetchCalls.some(
        (call) =>
          call.pathname.endsWith("/documents/doc-notes-1") &&
          call.method === "DELETE",
      ),
    ).toBe(true),
  );
  expect(onSelect).toHaveBeenCalledWith(null);
});

it("selects a document by its id from the collapsed list", async () => {
  const onSelect = vi.fn();
  render(
    <KbDocumentList
      kbName="account:u-2:kb:notes"
      selectedFile={null}
      onSelect={onSelect}
      collapsed
      onToggleCollapsed={vi.fn()}
    />,
  );
  fireEvent.click(await screen.findByRole("button", { name: "old/notes.txt" }));
  expect(onSelect).toHaveBeenCalledWith(
    expect.objectContaining({ document_id: "doc-notes-1", name: "old/notes.txt" }),
  );
});

it.each([
  ["a reader", { assigned: true, read_only: true }, false, []],
  ["a writer who does not own it", { assigned: true, read_only: false }, false, []],
  ["the owner", { assigned: false, read_only: false }, false, [SET_DEFAULT, DELETE]],
  ["an administrator", { assigned: true, read_only: false }, true, [DELETE]],
])("offers %s only the library settings they may change", async (_who, access, adminFlag, offered) => {
  isAdmin = adminFlag;
  const kb = { name: "notes", source: "user", metadata: {}, ...access } as unknown as KnowledgeBase;
  render(<KbSettingsSection kb={kb} onSetDefault={vi.fn()} onDelete={vi.fn()} />);
  await waitFor(() =>
    expect(fetchCalls.some((c) => c.pathname === "/api/auth/status")).toBe(true),
  );
  await waitFor(() => {
    const shown = [SET_DEFAULT, DELETE].filter((name) => screen.queryByRole("button", { name }));
    expect(shown).toEqual(offered);
  });
});

it("names the files a GitHub sync left alone", async () => {
  render(<KbGitHubSourcesSection kbName="notes" />);
  fireEvent.click(await screen.findByRole("button", { name: "Sync now" }));
  expect(await screen.findByText(/added by someone else: guide\.md, b\.md/)).toBeInTheDocument();
});
