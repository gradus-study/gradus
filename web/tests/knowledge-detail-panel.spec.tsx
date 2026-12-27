// MIT-licensed project file (not derived from DeepTutor sources).
/** Book detail panel focus, Escape handling, and scrolling. */
import { readFileSync } from "node:fs";
import { createRef } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { LibraryPermissions } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import { device, ownCatalog } from "./helpers/knowledge-detail";

vi.mock("@/hooks/useDevice", async () => (await import("./helpers/knowledge-detail")).deviceModule());

describe("KnowledgeBookDetail", () => {
  beforeEach(() => {
    device.desktop = true;
  });

  it("moves focus into the desktop panel and closes on Escape", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const onClose = vi.fn();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={onClose}
        onDeleted={vi.fn()}
      />,
    );
    expect(screen.getByRole("complementary")).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("keeps the desktop panel in view and scrolls a tall panel inside itself", () => {
    const css = readFileSync(
      "features/ui-layout/tm/knowledge/knowledge.css",
      "utf8",
    );
    const rule = css.match(/\.kn-detail\s*\{([^}]*)\}/)?.[1] ?? "";

    expect(rule).toMatch(/position:\s*sticky/);
    expect(rule).toMatch(/top:\s*16px/);
    expect(rule).toMatch(/max-height:\s*calc\(100dvh - 84px\)/);
    expect(rule).toMatch(/overflow-y:\s*auto/);
  });
});
