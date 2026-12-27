// MIT-licensed project file (not derived from DeepTutor sources).
import { useRef, useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";

import {
  KnowledgeCatalog,
  LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import { KnowledgeBookRow } from "@/features/ui-layout/tm/knowledge/KnowledgeBookRow";
import { initI18n } from "@/i18n/init";

import { rawBook, rawCatalog, rawLibrary } from "./knowledge-fixtures";

const device = vi.hoisted(() => ({ desktop: false }));
vi.mock("@/hooks/useDevice", () => ({
  useDevice: () => ({
    device: device.desktop ? "desktop" : "mobile",
    isMobile: !device.desktop,
    isTablet: false,
    isDesktop: device.desktop,
    isCompact: !device.desktop,
  }),
}));

initI18n("en");

const catalog = KnowledgeCatalog.fromResponse(
  rawCatalog({
    items: [
      rawBook({
        document_key: null,
        ocr: { state: "failed" },
      }),
    ],
    libraries: [rawLibrary({ book_count: 1 })],
  }),
  { isAdmin: false },
);
const row = catalog.rows({ allTab: true, etAlLabel: "et al." })[0];

function Harness() {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button ref={triggerRef} type="button" onClick={() => setOpen(true)}>
        Open details
      </button>
      {open ? (
        <KnowledgeBookDetail
          book={catalog.items[0]}
          library={catalog.libraries[0]}
          permissions={new LibraryPermissions(catalog.libraries[0], false)}
          returnFocusRef={triggerRef}
          onClose={() => setOpen(false)}
          onDeleted={vi.fn()}
        />
      ) : null}
    </>
  );
}

describe("knowledge page accessibility", () => {
  beforeEach(() => {
    device.desktop = false;
  });

  it("traps focus in the phone sheet and returns it to the row that opened it", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const trigger = screen.getByRole("button", { name: "Open details" });
    await user.click(trigger);

    expect(screen.getByRole("dialog", { name: /Automatic Control/ })).toBeInTheDocument();
    const close = screen.getByRole("button", { name: "Close" });
    expect(close).toHaveFocus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(screen.getByRole("dialog")).toContainElement(
      document.activeElement as HTMLElement,
    );

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it("states the recognition result in text, not only with colour", () => {
    render(
      <ul>
        <KnowledgeBookRow row={row} onOpen={vi.fn()} />
      </ul>,
    );
    const book = screen.getByRole("button", {
      name: /Automatic Control.*Recognition failed/,
    });
    expect(book).toHaveTextContent("Recognition failed");
  });
});
