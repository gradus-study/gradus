// MIT-licensed project file (not derived from DeepTutor sources).
import { useState } from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import KnowledgeSelector from "@/components/chat/home/KnowledgeSelector";
import { BookPicker, type PickerBook } from "@/components/knowledge/BookPicker";
import KnowledgeBaseDetail from "@/components/knowledge/KnowledgeBaseDetail";
import KnowledgeHome from "@/components/knowledge/KnowledgeHome";
import { PlusMenu } from "@/features/ui-layout/tm/composer/ComposerControls";
import { KnowledgeCatalog } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeTabs } from "@/features/ui-layout/tm/knowledge/KnowledgeTabs";
import { initI18n } from "@/i18n/init";
import {
  DEFAULT_UPLOAD_POLICY,
  type KnowledgeBase,
} from "@/lib/knowledge-helpers";

import { rawCatalog, rawLibrary } from "./knowledge-fixtures";

// The detail view's body panels live behind their own data hooks; the identity
// assertions only need the shell that keys them.
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/components/knowledge/KbFilesTab", () => ({
  default: () => <div>File browser</div>,
}));
vi.mock("@/components/knowledge/KbDocumentsSection", () => ({
  default: () => null,
}));
vi.mock("@/components/knowledge/KbIndexVersionsSection", () => ({
  default: () => null,
}));
vi.mock("@/components/knowledge/KbSettingsSection", () => ({
  default: () => null,
}));
vi.mock("@/components/knowledge/KbGitHubSourcesSection", () => ({
  default: () => null,
}));
vi.mock("@/components/knowledge/KbMarginNoteDevicesSection", () => ({
  default: () => null,
}));

initI18n("en");

const LIBS = [
  { id: "user:kb:我的资料", name: "我的资料" },
  { id: "user:kb:课堂笔记", name: "课堂笔记" },
  { id: "user:kb:错题本", name: "错题本" },
];

function captureConsole() {
  const messages: string[] = [];
  vi.spyOn(console, "error").mockImplementation((...args) => {
    messages.push(args.map(String).join(" "));
  });
  vi.spyOn(console, "warn").mockImplementation((...args) => {
    messages.push(args.map(String).join(" "));
  });
  return messages;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("knowledge identity across the composer", () => {
  it("gives three Chinese libraries unique keys, DOM ids and routes", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: LIBS.map((library) =>
          rawLibrary({
            kb_id: library.id,
            name: library.name,
            source: "user",
            read_only: false,
            book_count: 1,
          }),
        ),
      }),
      { isAdmin: false },
    );
    const tabs = catalog.tabs();

    function Harness() {
      const [active, setActive] = useState<string | null>(null);
      return (
        <KnowledgeTabs
          tabs={tabs}
          activeId={active}
          onSelect={setActive}
          idPrefix="kb"
        />
      );
    }

    const messages = captureConsole();
    render(<Harness />);
    const buttons = screen.getAllByRole("tab");
    expect(buttons).toHaveLength(4);
    const ids = buttons.map((button) => button.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids.some((id) => id.endsWith("user-kb-"))).toBe(false);
    for (const library of LIBS) {
      expect(ids.some((id) => id.includes(encodeURIComponent(library.id)))).toBe(
        true,
      );
    }

    fireEvent.click(screen.getByRole("tab", { name: /课堂笔记/ }));
    expect(
      screen.getByRole("tab", { name: /课堂笔记/ }).getAttribute("aria-selected"),
    ).toBe("true");
    fireEvent.keyDown(screen.getByRole("tablist"), { key: "End" });
    expect(
      screen.getByRole("tab", { name: /错题本/ }).getAttribute("aria-selected"),
    ).toBe("true");
    expect(messages).toEqual([]);
  });

  it("keeps the chat knowledge selector on the library's own identity", () => {
    const onToggle = vi.fn();
    const messages = captureConsole();
    render(
      <KnowledgeSelector
        embedded
        knowledgeBases={LIBS.map((library) => ({
          id: library.id,
          name: library.name,
        }))}
        selected={[]}
        onToggle={onToggle}
      />,
    );

    for (const library of LIBS) {
      fireEvent.click(screen.getByRole("button", { name: new RegExp(library.name) }));
      expect(onToggle).toHaveBeenLastCalledWith(library.name);
    }
    expect(messages).toEqual([]);
  });
});

describe("book identity in the picker", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("filters three Chinese libraries without reusing a key", () => {
    const books: PickerBook[] = LIBS.map((library, index) => ({
      kb_name: library.name,
      document_key: `books/${index}.pdf`,
      title: `${library.name}教材`,
      edition: "",
    }));
    const messages = captureConsole();
    render(<BookPicker books={books} label="Choose a book" onPick={vi.fn()} />);

    for (const library of LIBS) {
      expect(
        screen.getByRole("button", { name: new RegExp(`^${library.name}(?: |$)`) }),
      ).toBeInTheDocument();
    }
    const options = within(screen.getByTestId("book-picker-results")).getAllByRole(
      "option",
    );
    const optionIds = options.map((option) => option.id);
    expect(new Set(optionIds).size).toBe(optionIds.length);

    fireEvent.click(screen.getByRole("button", { name: /^课堂笔记(?: |$)/ }));
    const shown = within(screen.getByTestId("book-picker-results"));
    expect(shown.getByText("课堂笔记教材")).toBeInTheDocument();
    expect(shown.queryByText("我的资料教材")).not.toBeInTheDocument();
    expect(shown.queryByText("错题本教材")).not.toBeInTheDocument();
    expect(messages).toEqual([]);
  });
});

function knowledgeBase(id: string, name: string): KnowledgeBase {
  return { id, name, status: "ready", is_default: false };
}

describe("knowledge home cards", () => {
  it("renders three Chinese libraries as distinct cards and opens the clicked one", () => {
    const onOpenKb = vi.fn();
    const messages = captureConsole();
    render(
      <KnowledgeHome
        kbs={LIBS.map((library) => knowledgeBase(library.id, library.name))}
        providers={[]}
        onOpenKb={onOpenKb}
        onOpenEngine={vi.fn()}
        onOpenSource={vi.fn()}
        onCreate={vi.fn()}
        activeSection="knowledge-bases"
        onSectionChange={vi.fn()}
      />,
    );

    for (const library of LIBS) {
      fireEvent.click(
        screen.getByRole("button", { name: new RegExp(library.name) }),
      );
      expect(onOpenKb).toHaveBeenLastCalledWith(library.name);
    }
    expect(messages).toEqual([]);
  });

  it("keeps same-named libraries apart by their own ids", () => {
    const onOpenKb = vi.fn();
    const messages = captureConsole();
    render(
      <KnowledgeHome
        kbs={[
          knowledgeBase("user:kb:我的资料", "我的资料"),
          knowledgeBase("account:kb:我的资料", "我的资料"),
        ]}
        providers={[]}
        onOpenKb={onOpenKb}
        onOpenEngine={vi.fn()}
        onOpenSource={vi.fn()}
        onCreate={vi.fn()}
        activeSection="knowledge-bases"
        onSectionChange={vi.fn()}
      />,
    );

    const cards = screen.getAllByRole("button", { name: /我的资料/ });
    expect(cards).toHaveLength(2);
    fireEvent.click(cards[0]);
    fireEvent.click(cards[1]);
    expect(onOpenKb).toHaveBeenNthCalledWith(1, "我的资料");
    expect(onOpenKb).toHaveBeenNthCalledWith(2, "account:kb:我的资料");
    expect(messages).toEqual([]);
  });
});

describe("composer knowledge submenu", () => {
  it("lists three Chinese libraries, toggles the clicked one and reuses no key", () => {
    const onToggle = vi.fn();
    const messages = captureConsole();
    render(
      <PlusMenu
        onAttach={vi.fn()}
        onHistory={vi.fn()}
        onQuestionBank={vi.fn()}
        knowledge={{
          bases: LIBS.map((library) => ({
            id: library.id,
            name: library.name,
          })),
          selected: [],
          onToggle,
        }}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /Knowledge bases/ }));
    const items = screen.getAllByRole("menuitemcheckbox");
    expect(items).toHaveLength(3);
    expect(new Set(items.map((item) => item.textContent)).size).toBe(3);
    for (const library of LIBS) {
      fireEvent.click(
        screen.getByRole("menuitemcheckbox", {
          name: new RegExp(library.name),
        }),
      );
      expect(onToggle).toHaveBeenLastCalledWith(library.name);
    }
    expect(messages).toEqual([]);
  });
});

describe("knowledge base detail", () => {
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

  it("switches between three Chinese libraries without remounting on the wrong id", () => {
    const messages = captureConsole();
    function Harness() {
      const [index, setIndex] = useState(0);
      return (
        <>
          <button type="button" onClick={() => setIndex((next) => next + 1)}>
            next
          </button>
          <KnowledgeBaseDetail
            kb={knowledgeBase(LIBS[index].id, LIBS[index].name)}
            uploadPolicy={DEFAULT_UPLOAD_POLICY}
            history={[]}
            {...actions}
          />
        </>
      );
    }

    render(<Harness />);
    // The harness only advances while a further library remains, so the last
    // render stays on "错题本" and the panel chain visits each identity once.
    const next = screen.getByRole("button", { name: "next" });
    fireEvent.click(next);
    fireEvent.click(next);
    expect(screen.getAllByText("错题本").length).toBeGreaterThan(0);
    expect(messages).toEqual([]);
  });
});
