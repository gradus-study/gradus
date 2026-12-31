import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { BookPicker, formatAuthors, type PickerBook } from "@/components/knowledge/BookPicker";
import translations from "@/locales/en/app.json";
import zhTranslations from "@/locales/zh/app.json";

const translate = (key: string, vars?: Record<string, unknown>) => {
  let text = (translations as Record<string, string>)[key] ?? key;
  for (const [k, v] of Object.entries(vars ?? {})) text = text.replace(`{{${k}}}`, String(v));
  return text;
};
const i18nStub = { t: translate, i18n: { language: "en" } };
vi.mock("react-i18next", () => ({ useTranslation: () => i18nStub }));

// Synthetic data only.
const BOOKS: PickerBook[] = [
  { kb_name: "synth-math", document_id: "doc-algebra", title: "SYNTH Algebra", edition: "4" },
  { kb_name: "synth-math", document_id: "doc-calculus", title: "SYNTH Calculus", edition: "" },
  { kb_name: "synth-cs", document_id: "doc-algorithms", title: "SYNTH Algorithms", edition: "3" },
];
const results = () => within(screen.getByTestId("book-picker-results"));

describe("book picker", () => {
  it("rejects cross-library duplicate IDs by click and keyboard even after filtering to one library", () => {
    const onPick = vi.fn();
    render(<BookPicker books={[
      { kb_id: "admin:kb:notes", kb_name: "notes", document_id: "doc-duplicate", title: "SYNTH First", edition: "" },
      { kb_id: "user:kb:notes", kb_name: "notes", document_id: "doc-duplicate", title: "SYNTH Second", edition: "" },
    ]} label="Choose a book" onPick={onPick} />);
    for (const option of results().getAllByRole("option")) {
      expect(option).toHaveAttribute("aria-disabled", "true");
      fireEvent.click(option);
    }
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "Enter" });
    const chips = within(screen.getByTestId("book-picker-kb-chips")).getAllByRole("button");
    fireEvent.click(chips[2]);
    expect(results().getAllByRole("option")).toHaveLength(1);
    fireEvent.click(results().getByRole("option"));
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "Enter" });
    expect(onPick).not.toHaveBeenCalled();
  });

  it("keeps identity after a rename or move, while using paths only for search", () => {
    const onPick = vi.fn();
    const moved: PickerBook = {
      kb_name: "synthetic",
      document_id: "doc-stable",
      title: "SYNTH Renamed Book",
      path: "moved/renamed.pdf",
      edition: "",
    };
    const { rerender } = render(
      <BookPicker books={[{ ...moved, path: "original/book.pdf" }]} label="Choose a book" exclude={["synthetic\u0000doc-stable"]} onPick={onPick} />,
    );
    expect(results().queryByText(moved.title)).toBeNull();
    rerender(<BookPicker books={[moved]} label="Choose a book" exclude={["synthetic\u0000doc-stable"]} onPick={onPick} />);
    expect(results().queryByText(moved.title)).toBeNull();
    rerender(<BookPicker books={[moved]} label="Choose a book" onPick={onPick} />);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "moved/renamed.pdf" } });
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "Enter" });
    expect(onPick).toHaveBeenCalledWith(moved);
  });

  it("hides the knowledge-base chips when all books are in one knowledge base", () => {
    render(<BookPicker books={BOOKS.slice(0, 2)} label="Choose a book" onPick={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /^All\b/ })).toBeNull();
    // With one knowledge base the rows need not repeat its name.
    expect(results().queryByText(/synth-math/)).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("combobox"));
  });

  it("shows chips with per-library counts for two or more knowledge bases and combines the chip with the search", () => {
    const onPick = vi.fn();
    render(<BookPicker books={BOOKS} label="Choose a book" onPick={onPick} />);
    const allChip = screen.getByRole("button", { name: /^All\b/ });
    expect(allChip.getAttribute("aria-pressed")).toBe("true");
    expect(allChip.textContent).toContain("3");
    expect(screen.getByRole("button", { name: /^synth-math\b/ }).textContent).toContain("2");
    expect(screen.getByRole("button", { name: /^synth-cs\b/ }).textContent).toContain("1");
    // Without authors, rows do not fall back to showing the knowledge base name even in "All".
    expect(results().getByText("Edition 3")).toBeTruthy();
    expect(results().queryByText(/synth-cs/)).toBeNull();

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "alg" } });
    expect(results().getByText("SYNTH Algebra")).toBeTruthy();
    expect(results().getByText("SYNTH Algorithms")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^synth-cs\b/ }));
    expect(results().queryByText("SYNTH Algebra")).toBeNull();
    expect(results().getByText("SYNTH Algorithms")).toBeTruthy();
    expect(results().queryByText(/synth-cs/)).toBeNull();

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "calc" } });
    expect(results().getByText("No matching books")).toBeTruthy();

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "algo" } });
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "Enter" });
    expect(onPick).toHaveBeenCalledWith(BOOKS[2]);
  });

  it("moves through the results with the arrow keys and picks the highlighted one", () => {
    const onPick = vi.fn();
    render(<BookPicker books={BOOKS} label="Choose a book" onPick={onPick} />);
    const box = screen.getByRole("combobox");
    const options = screen.getAllByRole("option");
    expect(options[0].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(box, { key: "ArrowDown" });
    fireEvent.keyDown(box, { key: "ArrowDown" });
    expect(screen.getAllByRole("option")[2].getAttribute("aria-selected")).toBe("true");
    expect(box.getAttribute("aria-activedescendant")).toBe(screen.getAllByRole("option")[2].id);
    fireEvent.keyDown(box, { key: "ArrowUp" });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onPick).toHaveBeenCalledWith(BOOKS[1]);
    // Up from the first wraps to the last.
    fireEvent.keyDown(box, { key: "ArrowUp" });
    fireEvent.keyDown(box, { key: "ArrowUp" });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onPick).toHaveBeenLastCalledWith(BOOKS[2]);
  });

  it("leaves out excluded books and says when there are none", () => {
    const { rerender } = render(<BookPicker books={BOOKS} label="Choose a book" exclude={["synth-math\u0000doc-algebra"]} onPick={vi.fn()} />);
    expect(results().queryByText("SYNTH Algebra")).toBeNull();
    rerender(<BookPicker books={[]} label="Choose a book" onPick={vi.fn()} />);
    expect(screen.getByText("No books in the knowledge bases yet")).toBeTruthy();
  });

  it("keeps the picker within its container", () => {
    render(<BookPicker books={BOOKS} label="Choose a book" onPick={vi.fn()} />);
    const picker = screen.getByTestId("book-picker");
    expect(picker.className).toContain("min-w-0");
    expect(picker.className).toContain("max-w-full");
  });

  it("scrolls the knowledge-base chips sideways with a wheel and makes every chip focusable", () => {
    render(<BookPicker books={BOOKS} label="Choose a book" onPick={vi.fn()} />);
    const row = screen.getByTestId("book-picker-kb-chips");
    expect(row.className).toContain("overflow-x-auto");
    expect(row.className).toContain("hide-scrollbar");

    // jsdom has no layout: claim a row wider than its visible span so the handler engages.
    Object.defineProperty(row, "scrollWidth", { configurable: true, value: 600 });
    Object.defineProperty(row, "clientWidth", { configurable: true, value: 200 });
    row.scrollLeft = 0;
    fireEvent.wheel(row, { deltaY: 120 });
    expect(row.scrollLeft).toBe(120);
    // A trackpad's horizontal gesture is used as-is.
    fireEvent.wheel(row, { deltaX: -40, deltaY: 4 });
    expect(row.scrollLeft).toBe(80);
    // A line-based wheel (Firefox outside a trackpad) advances by lines.
    fireEvent.wheel(row, { deltaY: 1, deltaMode: 1 });
    expect(row.scrollLeft).toBe(96);

    const chips = within(row).getAllByRole("button");
    // 「All」 plus one chip per knowledge base, each reachable with Tab.
    expect(chips).toHaveLength(3);
    for (const chip of chips) expect(chip.tabIndex).toBe(0);
    const last = chips[chips.length - 1];
    last.focus();
    expect(document.activeElement).toBe(last);
  });

  it("shows disabled-at-ends scroll arrows when chips overflow and always scrolls back to the leftmost chip", () => {
    const manyBooks: PickerBook[] = Array.from({ length: 6 }, (_, i) => ({
      kb_name: `synth-kb-${i + 1}`,
      document_id: `stable-${i + 1}`,
      title: `SYNTH Book ${i + 1}`,
      edition: "",
    }));
    render(<BookPicker books={manyBooks} label="Choose a book" onPick={vi.fn()} />);
    const row = screen.getByTestId("book-picker-kb-chips");
    Object.defineProperty(row, "scrollWidth", { configurable: true, value: 600 });
    Object.defineProperty(row, "clientWidth", { configurable: true, value: 200 });
    row.scrollLeft = 0;
    fireEvent.scroll(row);

    const prev = screen.getByTestId("book-picker-kb-arrow-start") as HTMLButtonElement;
    const next = screen.getByTestId("book-picker-kb-arrow-end") as HTMLButtonElement;
    expect(prev.disabled).toBe(true);
    expect(next.disabled).toBe(false);

    // Scroll right to the end.
    fireEvent.click(next);
    expect(row.scrollLeft).toBe(160);
    expect(prev.disabled).toBe(false);
    expect(next.disabled).toBe(false);

    fireEvent.click(next);
    fireEvent.click(next);
    expect(row.scrollLeft).toBe(400);
    expect(next.disabled).toBe(true);
    expect(prev.disabled).toBe(false);

    // Scroll left all the way back to the leftmost chip (scrollLeft === 0).
    fireEvent.click(prev);
    fireEvent.click(prev);
    fireEvent.click(prev);
    expect(row.scrollLeft).toBe(0);
    expect(prev.disabled).toBe(true);
    expect(next.disabled).toBe(false);
  });

  it("updates arrow disabled state immediately from target when scrollBy smooth-scrolls asynchronously", () => {
    const manyBooks: PickerBook[] = Array.from({ length: 6 }, (_, i) => ({
      kb_name: `synth-kb-${i + 1}`,
      document_id: `stable-${i + 1}`,
      title: `SYNTH Book ${i + 1}`,
      edition: "",
    }));
    render(<BookPicker books={manyBooks} label="Choose a book" onPick={vi.fn()} />);
    const row = screen.getByTestId("book-picker-kb-chips");
    Object.defineProperty(row, "scrollWidth", { configurable: true, value: 600 });
    Object.defineProperty(row, "clientWidth", { configurable: true, value: 200 });
    row.scrollLeft = 0;
    fireEvent.scroll(row);

    // Simulate browser smooth scrollBy where scrollLeft has not yet moved synchronously.
    const scrollByMock = vi.fn();
    Object.defineProperty(row, "scrollBy", { configurable: true, value: scrollByMock });

    const prev = screen.getByTestId("book-picker-kb-arrow-start") as HTMLButtonElement;
    const next = screen.getByTestId("book-picker-kb-arrow-end") as HTMLButtonElement;
    expect(prev.disabled).toBe(true);
    expect(next.disabled).toBe(false);

    fireEvent.click(next);
    expect(scrollByMock).toHaveBeenCalledWith({ left: 160, behavior: "smooth" });
    expect(row.scrollLeft).toBe(0);
    expect(prev.disabled).toBe(false);
    expect(next.disabled).toBe(false);
  });

  it("keeps same-name admin and user libraries separate in chips and filtering", () => {
    const clashBooks: PickerBook[] = [
      { kb_id: "admin:kb:notes", kb_name: "notes", document_id: "adm.pdf", title: "SYNTH Admin Notes", edition: "" },
      { kb_id: "user:kb:notes", kb_name: "notes", document_id: "usr.pdf", title: "SYNTH User Notes", edition: "" },
    ];
    render(<BookPicker books={clashBooks} label="Choose a book" onPick={vi.fn()} />);
    const chips = within(screen.getByTestId("book-picker-kb-chips")).getAllByRole("button");
    // "All" + admin:kb:notes + user:kb:notes
    expect(chips).toHaveLength(3);
    fireEvent.click(chips[1]);
    expect(results().getByText("SYNTH Admin Notes")).toBeTruthy();
    expect(results().queryByText("SYNTH User Notes")).toBeNull();
    fireEvent.click(chips[2]);
    expect(results().queryByText("SYNTH Admin Notes")).toBeNull();
    expect(results().getByText("SYNTH User Notes")).toBeTruthy();
  });

  it("shows rows without a document_id as disabled with status text and ignores selection", () => {
    const onPick = vi.fn();
    const mixedBooks: PickerBook[] = [
      { kb_name: "synth-math", document_id: "", path: "queued/queued.pdf", title: "SYNTH Queued Draft", edition: "", status: "Queued" },
      { kb_name: "synth-math", document_id: "", path: "pending/pending.pdf", title: "SYNTH Pending Draft", edition: "" },
      { kb_name: "synth-math", document_id: "doc-ready", path: "ready/book.pdf", title: "SYNTH Ready Book", edition: "" },
    ];
    render(<BookPicker books={mixedBooks} label="Choose a book" onPick={onPick} />);

    const options = results().getAllByRole("option");
    expect(options).toHaveLength(3);
    expect(options[0].getAttribute("aria-disabled")).toBe("true");
    expect(options[0].textContent).toContain("Queued");
    expect(options[1].getAttribute("aria-disabled")).toBe("true");
    expect(options[1].textContent).toContain("Processing");
    expect(options[2].getAttribute("aria-disabled")).toBeNull();

    fireEvent.click(options[0]);
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "Enter" });
    expect(onPick).not.toHaveBeenCalled();

    fireEvent.click(options[2]);
    expect(onPick).toHaveBeenCalledTimes(1);
    expect(onPick).toHaveBeenCalledWith(mixedBooks[2]);
  });

  it("formats authors, truncates >2, handles authors_et_al, omits kb_name when empty, and searches by author", () => {
    const authoredBooks: PickerBook[] = [
      {
        kb_id: "admin:kb:kb-a",
        kb_name: "kb-a",
        document_id: "one.pdf",
        title: "SYNTH Same Title",
        edition: "2",
        authors: ["Alice Smith", "Bob Jones"],
      },
      {
        kb_id: "admin:kb:kb-b",
        kb_name: "kb-b",
        document_id: "two.pdf",
        title: "SYNTH Same Title",
        edition: "",
        authors: ["Carol White", "Dave Brown", "Eve Black"],
      },
      {
        kb_id: "admin:kb:kb-a",
        kb_name: "kb-a",
        document_id: "three.pdf",
        title: "SYNTH Et Al Book",
        edition: "",
        authors: ["Frank Miller"],
        authors_et_al: true,
      },
      {
        kb_id: "admin:kb:kb-b",
        kb_name: "kb-b",
        document_id: "four.pdf",
        title: "SYNTH No Author Book",
        edition: "",
      },
    ];

    render(<BookPicker books={authoredBooks} label="Choose a book" onPick={vi.fn()} />);

    expect(results().getByText("Edition 2 · Alice Smith, Bob Jones")).toBeTruthy();
    expect(results().getByText("Carol White, Dave Brown et al.")).toBeTruthy();
    expect(results().getByText("Frank Miller et al.")).toBeTruthy();
    expect(results().queryByText(/kb-a|kb-b/)).toBeNull();

    // Two books with the same title show their respective authors.
    const sameTitleOptions = results()
      .getAllByRole("option")
      .filter((opt) => opt.textContent?.includes("SYNTH Same Title"));
    expect(sameTitleOptions).toHaveLength(2);
    expect(sameTitleOptions[0].textContent).toContain("Alice Smith, Bob Jones");
    expect(sameTitleOptions[1].textContent).toContain("Carol White, Dave Brown et al.");

    // Search matches by author name.
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "Carol" } });
    expect(results().getAllByRole("option")).toHaveLength(1);
    expect(results().getByText("Carol White, Dave Brown et al.")).toBeTruthy();

    // Chinese locale formatting uses "、" and "等".
    const zhTranslate = (key: string) => (zhTranslations as Record<string, string>)[key] ?? key;
    expect(formatAuthors(["张三", "李四", "王五"], false, zhTranslate)).toBe("张三、李四 等");
    expect(formatAuthors(["张三", "李四"], false, zhTranslate)).toBe("张三、李四");
    expect(formatAuthors(["张三"], true, zhTranslate)).toBe("张三 等");
    expect(formatAuthors([], false, zhTranslate)).toBe("");
  });
});
