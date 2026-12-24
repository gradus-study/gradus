// MIT-licensed project file (not derived from DeepTutor sources).
import { act, createEvent, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import KbDocumentList from "@/components/knowledge/KbDocumentList";
import KbGitHubSourcesSection from "@/components/knowledge/KbGitHubSourcesSection";
import KbSettingsSection from "@/components/knowledge/KbSettingsSection";
import { moveKbFile } from "@/features/knowledge/api/files";
import type { KnowledgeBase } from "@/lib/knowledge-helpers";

const SET_DEFAULT = "Set as default";
const DELETE = "Delete knowledge base";

const fixtures = vi.hoisted(() => ({
  auth: { statusAvailable: true, enabled: true, isAdmin: false },
  t: (key: string) => key,
}));

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: fixtures.t }) }));
vi.mock("@/hooks/useAuthStatus", () => ({ useAuthStatus: () => fixtures.auth }));
vi.mock("@/lib/workspaces-api", () => ({
  listWorkspaces: vi.fn().mockResolvedValue([]),
  previewKnowledgeMove: vi.fn(),
}));
vi.mock("@/features/knowledge/api/sources", () => ({
  listGitHubSources: vi.fn().mockResolvedValue([{ id: "s", repo: "a/b", branch: "main" }]),
  syncGitHubSources: vi.fn().mockResolvedValue([
    { repo: "a/b", ok: true, files_kept: ["guide.md"] },
    { repo: "a/c", ok: true, files_kept: ["b.md"] },
  ]),
}));
vi.mock("@/features/knowledge/api/files", () => ({
  createKbFolder: vi.fn(),
  deleteKbFile: vi.fn(),
  listKnowledgeBaseFiles: vi
    .fn()
    .mockResolvedValue([
      { name: "unit", type: "folder" },
      { name: "notes.txt", type: "file", size: 1 },
    ]),
  moveKbFile: vi.fn().mockResolvedValue(undefined),
}));

beforeEach(() => {
  fixtures.auth.isAdmin = false;
  vi.mocked(moveKbFile).mockClear();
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
  await screen.findByRole("button", { name: "notes.txt" });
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
      fireEvent.drop(target, { dataTransfer: { getData: () => "old/notes.txt" } });
    });
  }
  const moves = ["unit", ""].map((folder) => ["old/notes.txt", folder]);
  expect(vi.mocked(moveKbFile).mock.calls.map((call) => call.slice(1, 3))).toEqual(
    readOnly ? [] : moves,
  );
});

it.each([
  ["a reader", { assigned: true, read_only: true }, false, []],
  ["a writer who does not own it", { assigned: true, read_only: false }, false, []],
  ["the owner", { assigned: false, read_only: false }, false, [SET_DEFAULT, DELETE]],
  ["an administrator", { assigned: true, read_only: false }, true, [DELETE]],
])("offers %s only the library settings they may change", async (_who, access, isAdmin, offered) => {
  fixtures.auth.isAdmin = isAdmin;
  const kb = { name: "notes", source: "user", metadata: {}, ...access } as unknown as KnowledgeBase;
  await act(async () => {
    render(<KbSettingsSection kb={kb} onSetDefault={vi.fn()} onDelete={vi.fn()} />);
  });
  const shown = [SET_DEFAULT, DELETE].filter((name) => screen.queryByRole("button", { name }));
  expect(shown).toEqual(offered);
});

it("names the files a GitHub sync left alone", async () => {
  render(<KbGitHubSourcesSection kbName="notes" />);
  fireEvent.click(await screen.findByRole("button", { name: "Sync now" }));
  expect(await screen.findByText(/added by someone else: guide\.md, b\.md/)).toBeInTheDocument();
});
