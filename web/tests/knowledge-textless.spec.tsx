// MIT-licensed project file (not derived from DeepTutor sources).
import { act, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";

import KbDocumentList from "@/components/knowledge/KbDocumentList";
import { listKnowledgeBaseFiles } from "@/features/knowledge/api/client";
import { OcrQueueClient } from "@/features/knowledge/api/ocrQueue";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { KnowledgeCatalog, LibraryPermissions } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { useTextlessFiles } from "@/features/ui-layout/tm/knowledge/useTextlessFiles";
import { initI18n } from "@/i18n/init";

import { signedIn, stubFetchWithAuth } from "./helpers/auth-status";
import { rawBook, rawCatalog, rawLibrary, rawQueueFile } from "./knowledge-fixtures";

const nav = vi.hoisted(() => ({ search: "" }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/knowledge-bases",
  useSearchParams: () => new URLSearchParams(nav.search),
  useParams: () => ({}),
}));
vi.mock("@/features/knowledge/api/client", async (original) => ({
  ...(await original<typeof import("@/features/knowledge/api/client")>()),
  listKnowledgeBaseFiles: vi.fn(),
}));

initI18n("en");

const MINE = "user:kb:mine";
const SHARED = "admin:kb:textbooks";
const MARK = "The AI cannot read this file";
const scan = (extra: Parameters<typeof rawBook>[0] = {}) =>
  rawBook({
    book_id: "scan",
    document_id: "doc-scan",
    kb_id: MINE,
    kb_name: "Mine",
    kb_source: "user",
    path: "scan.pdf",
    file_name: "scan.pdf",
    title: "Scanned notes",
    sha256: "a".repeat(64),
    ocr: { state: "done" },
    ...extra,
  });

function serve(books: ReturnType<typeof rawBook>[], queued: ReturnType<typeof rawQueueFile>[]) {
  vi.spyOn(KnowledgeCatalogClient, "list").mockResolvedValue(
    rawCatalog({
      total: books.length,
      items: books,
      libraries: [
        rawLibrary({ kb_id: MINE, name: "Mine", source: "user", read_only: false, book_count: 1 }),
        rawLibrary({ kb_id: SHARED, book_count: 1 }),
      ],
    }),
  );
  vi.spyOn(OcrQueueClient, "list").mockImplementation(async (kb) => ({
    files: kb === MINE ? queued : [],
  }));
}

afterEach(() => vi.unstubAllGlobals());

beforeEach(() => {
  vi.restoreAllMocks();
  stubFetchWithAuth(() => signedIn());
  nav.search = "";
  vi.mocked(listKnowledgeBaseFiles).mockReset().mockResolvedValue([
    { name: "scan.pdf", type: "file", document_id: "doc-scan", textless: true },
    { name: "notes.pdf", type: "file", document_id: "doc-notes", textless: false },
  ]);
});

it("marks the student's own files without text in the library, asking only about their own", async () => {
  serve(
    [scan(), scan({ book_id: "notes", document_id: "doc-notes", path: "notes.pdf", file_name: "notes.pdf", title: "Notes" })],
    [],
  );
  render(<TmKnowledgePage />);
  expect(await screen.findByRole("button", { name: /Scanned notes.*The AI cannot read this file/ })).toBeVisible();
  expect(screen.getAllByText(MARK)).toHaveLength(1);
  const asked = vi.mocked(listKnowledgeBaseFiles).mock.calls.map(([kb]) => kb);
  expect(new Set(asked)).toEqual(new Set([MINE]));
});

it("shows recognition instead while it runs, and the mark instead of its failure", async () => {
  serve([scan({ ocr: { state: "running" } })], []);
  const view = render(<TmKnowledgePage />);
  expect(await screen.findByRole("button", { name: /Scanned notes.*Recognising/ })).toBeVisible();
  await vi.waitFor(() => expect(listKnowledgeBaseFiles).toHaveBeenCalled());
  expect(screen.queryByText(MARK)).toBeNull();
  view.unmount();

  serve([scan({ ocr: { state: "failed" } })], [rawQueueFile({ name: "scan.pdf", state: "failed_or_manual" })]);
  render(<TmKnowledgePage />);
  expect(await screen.findByText(MARK)).toBeVisible();
  expect(screen.queryByText("Recognition failed")).toBeNull();
});

it("lets the student open a stored file whose text was not recognized", () => {
  const catalog = KnowledgeCatalog.fromResponse(
    rawCatalog({ total: 1, items: [scan({ ocr: { state: "failed" } })] }),
    { isAdmin: false },
  );
  const permissions = new LibraryPermissions(null, false);
  expect(permissions.canReadBook(catalog.items[0])).toBe(false);
  const marked = catalog.withTextless(new Map([[MINE, new Set(["doc-scan"])]]));
  expect(permissions.canReadBook(marked.items[0])).toBe(true);
  // A file of the same name in another library is another file.
  expect(catalog.withTextless(new Map([[SHARED, new Set(["doc-scan"])]]))).toBe(catalog);
});

it.each([
  ["ocr_running", "Recognising", MARK],
  ["failed_or_manual", MARK, "Recognising"],
  ["ingested", MARK, "Recognising"],
])("marks a file in the plain file list (%s)", async (state, shown, hidden) => {
  vi.spyOn(OcrQueueClient, "list").mockResolvedValue({
    files: [rawQueueFile({ name: "scan.pdf", state: state as "ocr_running" })],
  });
  render(
    <KbDocumentList kbName={MINE} selectedFile={null} onSelect={vi.fn()} collapsed={false} onToggleCollapsed={vi.fn()} />,
  );
  expect(await screen.findAllByText(shown)).toHaveLength(1);
  expect(screen.queryByText(hidden)).toBeNull();
});

it("shows the plain file list before the recognition queue has answered", async () => {
  let answer = (_: { files: [] }) => {};
  vi.spyOn(OcrQueueClient, "list").mockReturnValue(new Promise((resolve) => (answer = resolve)));
  render(
    <KbDocumentList kbName={MINE} selectedFile={null} onSelect={vi.fn()} collapsed={false} onToggleCollapsed={vi.fn()} />,
  );
  expect(await screen.findByText("scan.pdf")).toBeVisible();
  expect(screen.queryByText(MARK)).toBeNull();
  await act(async () => answer({ files: [] }));
  expect(screen.getByText(MARK)).toBeVisible();
});

it("asks a library again only when its books or recognition change, and uses slow answers", async () => {
  const snapshot = (queued: number) =>
    KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 1,
        items: [scan()],
        libraries: [
          rawLibrary({ kb_id: MINE, name: "Mine", source: "user", book_count: 1, ocr: { queued } }),
        ],
      }),
      { isAdmin: false },
    );
  const answers: ((textless: boolean) => Promise<void>)[] = [];
  vi.mocked(listKnowledgeBaseFiles).mockImplementation(
    () =>
      new Promise((resolve, reject) => {
        answers.push((textless) =>
          act(async () =>
            answers.length > 2 ? reject(new Error()) : resolve([{ name: "scan.pdf", type: "file", document_id: "doc-scan", textless }]),
          ),
        );
      }),
  );
  const { result, rerender } = renderHook(({ catalog }) => useTextlessFiles(catalog, null), {
    initialProps: { catalog: snapshot(1) },
  });
  const marked = () => result.current?.items[0].textless === true;
  rerender({ catalog: snapshot(1) });
  expect(answers).toHaveLength(1);
  rerender({ catalog: snapshot(0) });
  expect(answers).toHaveLength(2);
  // The first answer is late but better than none, until the second one comes.
  await answers[0](true);
  expect(marked()).toBe(true);
  await answers[1](false);
  expect(marked()).toBe(false);

  // After a failure the next snapshot asks again.
  rerender({ catalog: snapshot(2) });
  await answers[2](true);
  rerender({ catalog: snapshot(2) });
  expect(answers).toHaveLength(4);
});

it("says that a file is still being read, and asks again until it has been", async () => {
  serve([scan()], []);
  vi.mocked(listKnowledgeBaseFiles).mockResolvedValue([
    { name: "scan.pdf", type: "file", document_id: "doc-scan", textless: false, processing: true },
  ]);
  const view = render(<TmKnowledgePage />);
  expect(await screen.findByRole("button", { name: /Scanned notes.*Processing/ })).toBeVisible();
  view.unmount();

  const snapshot = () =>
    KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 1,
        items: [scan()],
        libraries: [rawLibrary({ kb_id: MINE, name: "Mine", source: "user", book_count: 1 })],
      }),
      { isAdmin: false },
    );
  const { result, rerender } = renderHook(({ catalog }) => useTextlessFiles(catalog, null), {
    initialProps: { catalog: snapshot() },
  });
  await vi.waitFor(() => expect(result.current?.processing).toBe(true));
  vi.mocked(listKnowledgeBaseFiles).mockResolvedValue([{ name: "scan.pdf", type: "file", document_id: "doc-scan" }]);
  await act(async () => rerender({ catalog: snapshot() }));
  expect(result.current?.processing).toBe(false);
});

it("asks again after a minute, since a file is marked only once it has been read", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  try {
    const now = Date.UTC(2026, 0, 2, 3, 4, 5);
    vi.setSystemTime(now);
  vi.mocked(listKnowledgeBaseFiles).mockResolvedValue([{ name: "scan.pdf", type: "file", document_id: "doc-scan" }]);
    const snapshot = () =>
      KnowledgeCatalog.fromResponse(
        rawCatalog({
          total: 1,
          items: [scan()],
          libraries: [rawLibrary({ kb_id: MINE, name: "Mine", source: "user", book_count: 1 })],
        }),
        { isAdmin: false },
      );
    const { result, rerender } = renderHook(({ catalog }) => useTextlessFiles(catalog, null), {
      initialProps: { catalog: snapshot() },
    });
    vi.mocked(listKnowledgeBaseFiles).mockResolvedValue([
      { name: "scan.pdf", type: "file", document_id: "doc-scan", textless: true },
    ]);
    vi.setSystemTime(now + 50_000);
    await act(async () => rerender({ catalog: snapshot() }));
    expect(listKnowledgeBaseFiles).toHaveBeenCalledTimes(1);
    vi.setSystemTime(now + 61_000);
    await act(async () => rerender({ catalog: snapshot() }));
    expect(listKnowledgeBaseFiles).toHaveBeenCalledTimes(2);
    expect(result.current?.items[0].textless).toBe(true);
  } finally {
    vi.useRealTimers();
  }
});
