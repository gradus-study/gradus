// MIT-licensed project file (not derived from DeepTutor sources).
// Reader header overflow menu keyboard behavior.
import { useRef, useState } from "react";

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import {
  ReaderHeaderMenu,
  type ReaderHeaderMenuItem,
} from "@/features/ui-layout/tm/reader/ReaderHeaderMenu";

describe("reader header menu keyboard", () => {
  // The overflow menu is phone-only now. Exercise the menu itself so the
  // roving-focus contract is still covered without pretending a desktop row
  // has a trigger.
  function MenuHarness() {
    const triggerRef = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(true);
    const items: ReaderHeaderMenuItem[] = [
      { id: "toc", label: "Table of contents", icon: null, onSelect: vi.fn() },
      {
        id: "layout",
        label: "Show one page at a time",
        icon: null,
        onSelect: vi.fn(),
      },
    ];
    return (
      <>
        <button ref={triggerRef} type="button">
          More actions
        </button>
        {open ? (
          <ReaderHeaderMenu
            id="reader-menu"
            label="Reader options"
            items={items}
            triggerRef={triggerRef}
            onClose={(restoreFocus) => {
              setOpen(false);
              if (restoreFocus) triggerRef.current?.focus();
            }}
          />
        ) : null}
      </>
    );
  }

  it("focuses the first item, moves with the arrow keys, and closes with Escape", async () => {
    render(<MenuHarness />);
    const menu = await screen.findByRole("menu", { name: "Reader options" });
    const items = Array.from(
      menu.querySelectorAll<HTMLElement>('[role^="menuitem"]'),
    );
    expect(items.length).toBeGreaterThan(1);
    await waitFor(() => expect(items[0]).toHaveFocus());

    fireEvent.keyDown(menu, { key: "ArrowDown" });
    expect(items[1]).toHaveFocus();
    fireEvent.keyDown(menu, { key: "End" });
    expect(items[items.length - 1]).toHaveFocus();
    fireEvent.keyDown(menu, { key: "Escape" });

    expect(screen.queryByRole("menu")).toBeNull();
    expect(screen.getByRole("button", { name: "More actions" })).toHaveFocus();
  });
});

