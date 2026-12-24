// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  getKbStudentVisibility,
  reindexKnowledgeBase,
  setKbStudentVisibility,
} from "@/features/knowledge/api/client";
import {
  KnowledgeCatalog,
  LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeLibraryMenu } from "@/features/ui-layout/tm/knowledge/KnowledgeLibraryMenu";
import { initI18n } from "@/i18n/init";

import { rawCatalog, rawLibrary } from "./knowledge-fixtures";

vi.mock("@/features/knowledge/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/knowledge/api/client")>()),
  getKbStudentVisibility: vi.fn(),
  setKbStudentVisibility: vi.fn(),
  reindexKnowledgeBase: vi.fn(),
  deleteKnowledgeBase: vi.fn(),
}));

initI18n("en");

function library(source: "user" | "admin") {
  const catalog = KnowledgeCatalog.fromResponse(
    rawCatalog({
      libraries: [
        rawLibrary({
          kb_id: source === "user" ? "user:kb:mine" : "admin:kb:textbooks",
          name: source === "user" ? "Mine" : "Textbooks",
          source,
          read_only: false,
        }),
      ],
    }),
    { isAdmin: false },
  );
  return catalog.libraries[0];
}

describe("KnowledgeLibraryMenu", () => {
  beforeEach(() => {
    vi.mocked(getKbStudentVisibility).mockResolvedValue(true);
    vi.mocked(setKbStudentVisibility).mockResolvedValue(false);
    vi.mocked(reindexKnowledgeBase).mockResolvedValue({});
  });

  it("gives a student re-index and delete on their own library only", async () => {
    const user = userEvent.setup();
    const own = library("user");
    render(
      <KnowledgeLibraryMenu
        library={own}
        permissions={new LibraryPermissions(own, false)}
        onChanged={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Actions for Mine" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "Re-index",
      "Delete knowledge base",
    ]);
    expect(screen.queryByRole("menuitemcheckbox")).not.toBeInTheDocument();
    expect(screen.queryByText(/retry failed/i)).not.toBeInTheDocument();
  });

  it("gives an admin the three approved items, with keyboard focus returning to the trigger", async () => {
    const user = userEvent.setup();
    const shared = library("admin");
    render(
      <KnowledgeLibraryMenu
        library={shared}
        permissions={new LibraryPermissions(shared, true)}
        onChanged={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    const trigger = screen.getByRole("button", {
      name: "Actions for Textbooks",
    });
    await user.click(trigger);
    const items = [
      screen.getByRole("menuitem", { name: "Re-index" }),
      screen.getByRole("menuitemcheckbox", { name: "Visible to students" }),
      screen.getByRole("menuitem", { name: "Delete knowledge base" }),
    ];
    expect(items[1]).toHaveFocus();

    await user.keyboard("{ArrowDown}");
    expect(items[2]).toHaveFocus();
    await user.keyboard("{ArrowUp}");
    expect(items[1]).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it("stores the visibility switch when it is toggled", async () => {
    const user = userEvent.setup();
    const shared = library("admin");
    render(
      <KnowledgeLibraryMenu
        library={shared}
        permissions={new LibraryPermissions(shared, true)}
        onChanged={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Actions for Textbooks" }));
    const toggle = await screen.findByRole("menuitemcheckbox", {
      name: "Visible to students",
    });
    expect(toggle).toHaveAttribute("aria-checked", "true");
    await user.click(toggle);
    expect(setKbStudentVisibility).toHaveBeenCalledWith("Textbooks", false);
    expect(toggle).toHaveAttribute("aria-checked", "false");
  });
});
