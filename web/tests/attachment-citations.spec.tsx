// MIT-licensed project file (not derived from DeepTutor sources).
// A citation of a file the learner sent opens that file.

import { act, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AssistantResponse from "@/components/common/AssistantResponse";
import {
  ReaderTabProvider,
  useReaderTabOpener,
  type ReaderTabController,
} from "@/context/ReaderTabContext";
import { ReaderTabBody } from "@/features/ui-layout/tm/reader/ReaderTabBody";
import { TmReader } from "@/features/ui-layout/tm/reader/TmReader";
import { compactTracePreview } from "@/core/turn/trace-memory";
import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import {
  CitationNavigation,
  CitationResolver,
  readSidebarReaderState,
  writeSidebarReaderState,
  type ReaderTabTarget,
} from "@/lib/reader";
import { ExistingApiReaderDataSource } from "@/core/reading/library-book";
import { signedIn } from "./helpers/auth-status";
import { jsonResponse } from "./helpers/boundary";
import { readerTest } from "./helpers/reader";

initI18n("zh");
configure({ asyncUtilTimeout: 5000 });

const pdf = vi.hoisted(() => ({
  documents: [] as Array<Record<string, unknown>>,
  numPages: 9,
  fail: false,
  /** Holding this keeps the document from opening, as a long file does. */
  opening: null as Promise<void> | null,
  /** The document opens, but none of its pages can be drawn. */
  unpaintable: false,
}));

const route = vi.hoisted(() => ({ bookId: "", search: "" }));

vi.mock("next/navigation", () => ({
  useParams: () => ({ bookId: route.bookId }),
  useSearchParams: () => new URLSearchParams(route.search),
  useRouter: () => ({ replace: vi.fn(), back: vi.fn(), push: vi.fn() }),
}));

// The file is fetched part by part before pdf.js sees it; `page-view/file-range-retries.spec.tsx` covers that.
vi.mock("@/page-view/pdf-file", () => ({
  openFile: async (_pdfjs: unknown, url: string) => ({
    source: { url }, isMissing: () => false, again() {},
  }),
}));

vi.mock("@/page-view/pdfjs", () => ({
  outputScale: () => 1,
  pdfjsWasmUrl: () => "/pdfjs/wasm/",
  pdfjsCMapUrl: () => "/pdfjs/cmaps/",
  loadPdfjs: async () => ({
    getDocument: (options: Record<string, unknown>) => {
      pdf.documents.push(options);
      return {
        destroy: async () => undefined,
        promise: pdf.fail
          ? Promise.reject(new Error("not a PDF"))
          : (pdf.opening ?? Promise.resolve()).then(() => ({
              numPages: pdf.numPages,
              getPage: async () => ({
                cleanup: async () => undefined,
                getViewport: ({ scale }: { scale: number }) => ({
                  width: 600 * scale,
                  height: 800 * scale,
                }),
                render: () => ({
                  promise: pdf.unpaintable
                    ? Promise.reject(new Error("bad page"))
                    : Promise.resolve(),
                  cancel: () => undefined,
                }),
                getTextContent: async () => ({ items: [] }),
              }),
            })),
      };
    },
    TextLayer: class {
      async render() {}
      cancel() {}
    },
  }),
}));

const ANSWER = "先量内径 [1]。\n\n### 参考与引用\n[1] 指导书.pdf, p.3\n";

/** A row as `tests/services/session/test_cited_attachments.py` proves the server sends it. */
function row(filename = "指导书.pdf", attachment?: Record<string, unknown>) {
  return {
    n: 1,
    type: "rag",
    title: filename,
    document_id: "attachment:5c5c82a0",
    page: 3,
    chunk_id: "attachment:5c5c82a0:2:0",
    attachment: attachment ?? {
      session_id: "unified_1",
      attachment_id: "5c5c82a0",
      filename,
      mime_type: "application/pdf",
    },
  };
}

function eventsOf(...rows: unknown[]) {
  return [
    {
      type: "sources",
      source: "tm_mastery",
      stage: "responding",
      turn_id: "turn-1",
      seq: 7,
      metadata: { sources: rows },
    },
  ] as never;
}

function targetOf(source: unknown): ReaderTabTarget {
  const resolved = CitationResolver.fromEvents(eventsOf(source)).resolve("1");
  if (resolved?.kind !== "book") throw new Error("The citation opens no reader");
  return resolved.target;
}

const requests: Array<{ url: URL; range: string | null }> = [];
let respond: (url: URL) => Response;

beforeEach(() => {
  pdf.documents.length = 0;
  pdf.numPages = 9;
  pdf.fail = false;
  pdf.opening = null;
  pdf.unpaintable = false;
  requests.length = 0;
  respond = () => new Response("x", { status: 206 });
  invalidateAuthStatusCache();
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), window.location.origin);
    // The reader route asks who is signed in; only file reads are recorded.
    if (url.pathname === "/api/auth/status") {
      return jsonResponse(signedIn({ user_id: "learner-1" }));
    }
    if (url.pathname === "/api/kb-catalog/books") {
      const slides = [
        ["doc-training-pptx", "第一章/培训.pptx"],
        ["doc-large-pptx", "大/培训.pptx"],
        ["doc-slow-pptx", "慢/培训.pptx"],
      ];
      return Response.json({
        total: slides.length,
        items: slides.map(([documentId, path]) => ({
          kb_name: "我的资料",
          kb_id: "account:kb:我的资料",
          kb_source: "user",
          path,
          document_id: documentId,
          title: "培训",
        })),
      });
    }
    if (url.pathname.endsWith("/book-catalog")) {
      return Response.json({ source: "none", sections: [] });
    }
    requests.push({ url, range: new Headers(init?.headers).get("range") });
    return respond(url);
  });
  Element.prototype.scrollIntoView = vi.fn();
  URL.createObjectURL = vi.fn(() => "blob:converted");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

function openReader(target: ReaderTabTarget, onOpenInLibrary = vi.fn()) {
  render(
    <ReaderTabBody
      target={target}
      userId="learner-1"
      onPageChange={vi.fn()}
      onOpenInLibrary={onOpenInLibrary}
      onBack={vi.fn()}
    />,
  );
}

function actions(): string[] {
  return Array.from(document.querySelectorAll<HTMLElement>("[data-reader-action]")).map(
    (element) => element.dataset.readerAction ?? "",
  );
}

function pathsAsked(): string[] {
  return requests.map(({ url }) => decodeURIComponent(url.pathname));
}

describe("a citation of a sent file", () => {
  it("opens the file at the cited page, under its own name", async () => {
    let controller: ReaderTabController | null = null;
    function Probe() {
      const opener = useReaderTabOpener();
      useEffect(() => {
        controller = opener;
      }, [opener]);
      return null;
    }
    render(
      <ReaderTabProvider>
        <Probe />
        <AssistantResponse content={ANSWER} events={eventsOf(row())} />
      </ReaderTabProvider>,
    );
    const open = vi.fn(() => true);
    controller!.setOpenHandler(open);
    fireEvent.click((await screen.findAllByRole("link", { name: "1" }))[0]);
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({ label: "指导书.pdf", pageId: "3", citedPageId: "3" }),
    );
    expect(screen.getByText(/指导书\.pdf/)).toBeInTheDocument();
  });

  it("is not recognized by its key alone, and never opens a book", () => {
    const { attachment: _mark, ...bare } = row();
    expect(CitationResolver.fromEvents(eventsOf(bare)).resolve("1")).toBeNull();
    const stale = { ...row("指导书.pdf", { missing: true }), kb_name: "kb_textbooks" };
    expect(targetOf(stale).bookId.startsWith("kb2.")).toBe(false);
  });

  it("survives the preview a finished turn is reduced to", () => {
    const { events } = compactTracePreview(eventsOf(row()));
    const resolved = CitationResolver.fromEvents(events).resolve("1");
    expect(resolved).toEqual(CitationResolver.fromEvents(eventsOf(row())).resolve("1"));
  });

  it("opens again after a refresh, and full screen on a phone", () => {
    const target = targetOf(row());
    writeSidebarReaderState(target);
    expect(readSidebarReaderState()).toMatchObject({
      bookId: target.bookId,
      pageId: "3",
      citedPageId: "3",
    });
    const navigate = vi.fn();
    CitationNavigation.openReader(target, {
      narrow: true,
      openBesideConversation: () => false,
      navigate,
    });
    expect(navigate).toHaveBeenCalledWith(expect.stringContaining(target.bookId));
    expect(navigate).toHaveBeenCalledWith(expect.stringContaining("page=3"));
  });
});

describe("the reader showing a sent file", () => {
  readerTest("reads a PDF from its original and asks no library route", async () => {
    openReader(targetOf(row()));
    expect(await screen.findByRole("heading", { name: "指导书.pdf" })).toBeInTheDocument();
    await waitFor(() => expect(pdf.documents.length).toBeGreaterThan(0));
    const opened = new URL(String(pdf.documents[0].url), window.location.origin);
    expect(decodeURIComponent(opened.pathname)).toBe(
      "/files/attachments/unified_1/5c5c82a0/指导书.pdf",
    );
    await waitFor(() =>
      expect(document.querySelector("[data-reader-page-total]")).toHaveTextContent("/ 9"),
    );
    expect(screen.getByRole("textbox")).toHaveValue("3");
    expect(requests.map(({ range }) => range)).toEqual(["bytes=0-0"]);
    expect(pathsAsked().some((path) => path.includes("knowledge"))).toBe(false);
    expect(screen.queryByText("图片加载失败。")).toBeNull();
    // Reflow, contents and the library entry do not exist for a sent file.
    expect(actions()).toEqual(expect.arrayContaining(["open", "layout"]));
    for (const absent of ["mode", "toc", "library"]) expect(actions()).not.toContain(absent);
  });

  readerTest("shows the cited page's image until the PDF has painted it", async () => {
    let open = () => {};
    pdf.opening = new Promise((resolve) => (open = resolve));
    openReader(targetOf(row()));
    const image = await screen.findByRole("img", { name: "第 3 页" });
    // Nobody knows yet how many pages there are.
    expect(document.querySelector("[data-reader-page-total]")).toBeNull();
    expect(screen.queryByText(/共 \d+ 页/)).toBeNull();
    const shown = new URL(image.getAttribute("src")!, window.location.origin);
    expect(shown.pathname).toBe("/files/attachments/unified_1/5c5c82a0/pages/3");
    expect(shown.searchParams.get("filename")).toBe("指导书.pdf");
    await waitFor(() => expect(pdf.documents).toHaveLength(1));

    // An image that fails is no news while the PDF still loads.
    fireEvent.error(image);
    expect(screen.queryByText("图片加载失败。")).toBeNull();
    expect(document.querySelector("[data-reader-scroll]")).not.toBeNull();

    open();
    await waitFor(() => expect(document.querySelector("[data-reader-scroll]")).toBeNull());
    expect(document.querySelector("[data-reader-pdf-surface]")).not.toBeNull();
    expect(screen.getByRole("textbox")).toHaveValue("3");
    expect(document.querySelector("[data-reader-page-total]")).toHaveTextContent("/ 9");
  });

  const pages = () => within(document.querySelector<HTMLElement>("[data-reader-scroll]")!);

  readerTest("says that a page cannot be shown when neither its image nor the PDF can", async () => {
    pdf.unpaintable = true;
    openReader(targetOf(row()));
    fireEvent.error(await screen.findByRole("img", { name: /第 3 页/ }));
    expect(await pages().findByText("这一页无法渲染。")).toBeInTheDocument();
    expect(screen.queryByText("图片加载失败。")).toBeNull();
    fireEvent.click(pages().getByRole("button", { name: "重试" }));
    expect(pages().getByRole("img", { name: /第 3 页/ })).toBeInTheDocument();
  });

  readerTest("stops the spinner of a page without image once the PDF is late", async () => {
    const real = window.setTimeout.bind(window);
    const late: Array<() => void> = [];
    vi.spyOn(window, "setTimeout").mockImplementation(((run: () => void, ms?: number) =>
      ms === 30_000 ? late.push(run) : real(run, ms)) as typeof window.setTimeout);
    let open = () => {};
    pdf.opening = new Promise((resolve) => (open = resolve));
    openReader(targetOf(row()));
    fireEvent.error(await screen.findByRole("img", { name: "第 3 页" }));
    expect(pages().queryByText("这一页无法渲染。")).toBeNull();
    act(() => late.at(-1)!());
    expect(pages().getByText("这一页无法渲染。")).toBeInTheDocument();
    // The PDF is still waited for, and takes over when it arrives.
    open();
    await waitFor(() => expect(document.querySelector("[data-reader-scroll]")).toBeNull());
    vi.mocked(window.setTimeout).mockRestore();
  });

  readerTest("keeps the page image when the PDF fails, and can open it again", async () => {
    pdf.fail = true;
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    openReader(targetOf(row()));
    fireEvent.load(await screen.findByRole("img", { name: "第 3 页" }));
    const notice = within(await screen.findByRole("alert"));
    expect(notice.getByText("这份文档无法打开。")).toBeInTheDocument();
    expect(notice.getByRole("link", { name: "下载" })).toHaveAttribute(
      "href",
      expect.stringContaining("/files/attachments/unified_1/5c5c82a0/"),
    );
    expect(screen.getByRole("img", { name: "第 3 页" })).toBeInTheDocument();
    expect(document.querySelector("[data-reader-page-total]")).toBeNull();

    pdf.fail = false;
    fireEvent.click(notice.getByRole("button", { name: "重试" }));
    expect(screen.getByRole("img", { name: "第 3 页" })).toBeInTheDocument();
    await waitFor(() => expect(document.querySelector("[data-reader-scroll]")).toBeNull());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("textbox")).toHaveValue("3");
    expect(document.querySelector("[data-reader-page-total]")).toHaveTextContent("/ 9");
  });

  readerTest("keeps the cited page when only a neighbour's image fails", async () => {
    let fail = (_error: Error) => {};
    pdf.opening = new Promise((_, reject) => (fail = reject));
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    openReader(targetOf(row()));
    await screen.findByRole("img", { name: "第 3 页" });
    fireEvent.error(await screen.findByRole("img", { name: "第 2 页" }));
    await act(async () => fail(new Error("not a PDF")));
    expect(await screen.findByText("这份文档无法打开。")).toBeInTheDocument();
    expect(document.querySelector("[data-reader-pdf-notice]")).not.toBeNull();
    expect(screen.getByRole("img", { name: "第 3 页" })).toBeInTheDocument();
  });

  readerTest("does not guess the page count of a file that is opened again", async () => {
    const reader = (target: ReaderTabTarget) => (
      <ReaderTabBody
        target={target}
        userId="learner-1"
        onPageChange={vi.fn()}
        onOpenInLibrary={vi.fn()}
        onBack={vi.fn()}
      />
    );
    const total = () => document.querySelector("[data-reader-page-total]");
    const view = render(reader(targetOf(row())));
    await waitFor(() => expect(total()).toHaveTextContent("/ 9"));
    pdf.opening = new Promise(() => {});
    view.rerender(reader(targetOf(row("另一份.pdf"))));
    await screen.findByRole("heading", { name: "另一份.pdf" });
    view.rerender(reader(targetOf(row())));
    await screen.findByRole("heading", { name: "指导书.pdf" });
    await screen.findByRole("img", { name: "第 3 页" });
    expect(total()).toBeNull();
  });

  readerTest("shows only the message when the page image fails as well", async () => {
    pdf.fail = true;
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    openReader(targetOf(row()));
    const image = await screen.findByRole("img", { name: "第 3 页" });
    await screen.findByRole("alert");
    fireEvent.error(image);
    expect(screen.getAllByText("这份文档无法打开。")).toHaveLength(1);
    expect(screen.queryByText("这一页无法渲染。")).toBeNull();
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });

  readerTest("shows slides through the Office preview, at the cited slide", async () => {
    respond = (url) =>
      url.pathname === "/api/file-preview/pdf"
        ? new Response("%PDF", { headers: { "content-type": "application/pdf" } })
        : new Response("x", { status: 206 });
    openReader(targetOf(row("培训.pptx")));
    await waitFor(() => expect(pdf.documents[0]?.url).toBe("blob:converted"));
    const source = requests.at(-1)!.url.searchParams.get("source")!;
    expect(decodeURIComponent(new URL(source, "http://x").pathname)).toBe(
      "/files/attachments/unified_1/5c5c82a0/培训.pptx",
    );
    await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue("3"));
  });

  const lecture = {
    n: 1,
    type: "rag",
    kb_name: "account:kb:我的资料",
    file_name: "第一章/培训.pptx",
    document_id: "doc-training-pptx",
    page: 3,
  };

  readerTest("shows the slides of a library at the cited slide", async () => {
    respond = (url) =>
      url.pathname === "/api/file-preview/pdf"
        ? new Response("%PDF", { headers: { "content-type": "application/pdf" } })
        : new Response("x", { status: 206 });
    openReader(targetOf(lecture));
    await waitFor(() => expect(pdf.documents[0]?.url).toBe("blob:converted"));
    const source = requests.at(-1)!.url.searchParams.get("source")!;
    expect(decodeURIComponent(new URL(source, "http://x").pathname)).toBe(
      "/api/knowledge-bases/我的资料/documents/doc-training-pptx/file",
    );
    await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue("3"));
    expect(screen.getByRole("heading", { name: "培训.pptx" })).toBeInTheDocument();
    expect(requests.some(({ url }) => /source-page/.test(url.pathname))).toBe(false);
  });

  readerTest("does not open library slides without a document id", async () => {
    const { document_id: _omitted, ...legacyLecture } = lecture;
    expect(CitationResolver.fromEvents(eventsOf(legacyLecture)).resolve("1")).toBeNull();
    expect(requests).toHaveLength(0);
  });

  readerTest("shows the new slides after a file was replaced under its name", async () => {
    let version = '"1"';
    let count = 0;
    URL.createObjectURL = vi.fn(() => `blob:converted-${(count += 1)}`);
    respond = (url) =>
      url.pathname === "/api/file-preview/pdf"
        ? new Response("%PDF", { headers: { "content-type": "application/pdf" } })
        : new Response("x", { status: 206, headers: { etag: version } });
    const source = new ExistingApiReaderDataSource();
    const { bookId } = targetOf(lecture);
    const shown = async () => (await source.getBook(bookId)).originalPdfUrl;
    expect([await shown(), await shown()]).toEqual(["blob:converted-1", "blob:converted-1"]);
    version = '"2"';
    expect([await shown(), await shown()]).toEqual(["blob:converted-2", "blob:converted-2"]);
    await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:converted-1"));
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(1);
  });

  readerTest("offers only the download of slides over the size limit", async () => {
    respond = (url) =>
      url.pathname === "/api/file-preview/pdf"
        ? new Response("", { status: 413 })
        : new Response("x", { status: 206 });
    openReader(targetOf({
      ...lecture,
      document_id: "doc-large-pptx",
      file_name: "大/培训.pptx",
    }));
    expect(
      await screen.findByText("文件太大，不能在这里预览。请下载后查看。"),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "下载" })).toHaveAttribute(
      "href",
      "/api/knowledge-bases/%E6%88%91%E7%9A%84%E8%B5%84%E6%96%99/documents/doc-large-pptx/file",
    );
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
    expect(pdf.documents).toHaveLength(0);
  });

  readerTest("names the file, and no page, while slides are converted", async () => {
    let convert = (_response: Response) => {};
    const converting = new Promise<Response>((resolve) => (convert = resolve));
    respond = (url) =>
      url.pathname === "/api/file-preview/pdf"
        ? (converting as unknown as Response)
        : new Response("x", { status: 206 });
    openReader(targetOf({
      ...lecture,
      document_id: "doc-slow-pptx",
      file_name: "慢/培训.pptx",
    }));
    expect(await screen.findByRole("heading", { name: "培训.pptx" })).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("");
    expect(screen.queryByText(/第 0 页/)).toBeNull();
    expect(pdf.documents).toHaveLength(0);
    expect(requests.find(({ url }) => url.pathname === "/api/file-preview/pdf")
      ?.url.searchParams.get("source")).toBe(
      "/api/knowledge-bases/%E6%88%91%E7%9A%84%E8%B5%84%E6%96%99/documents/doc-slow-pptx/file",
    );
    convert(new Response("%PDF", { headers: { "content-type": "application/pdf" } }));
    await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue("3"));
  });

  readerTest("says that the slides of a library are deleted", async () => {
    respond = (url) => {
      if (url.pathname.includes("/documents/") && url.pathname.endsWith("/file")) {
        return new Response("", { status: 404 });
      }
      if (url.pathname.startsWith("/api/knowledge-bases/")) {
        return new Response(JSON.stringify({ name: "我的资料" }), { status: 200 });
      }
      return new Response("", { status: 404 });
    };
    openReader(targetOf(lecture));
    expect(await screen.findByText("这份文件已经删除。")).toBeInTheDocument();
  });

  readerTest("offers retry and the original when slides cannot be converted", async () => {
    respond = (url) =>
      url.pathname === "/api/file-preview/pdf"
        ? new Response("", { status: 503 })
        : new Response("x", { status: 206 });
    openReader(targetOf(row("讲义.docx")));
    expect(await screen.findByText("这份文档无法打开。")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "讲义.docx" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "下载" })).toHaveAttribute(
      "href",
      expect.stringContaining("/files/attachments/unified_1/5c5c82a0/"),
    );
    respond = (url) =>
      url.pathname === "/api/file-preview/pdf"
        ? new Response("%PDF", { headers: { "content-type": "application/pdf" } })
        : new Response("x", { status: 206 });
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(pdf.documents[0]?.url).toBe("blob:converted"));
  });

  readerTest("shows a picture as one page", async () => {
    openReader(targetOf(row("板书.png")));
    const image = await screen.findByRole("img", { name: /1/ });
    expect(decodeURIComponent(image.getAttribute("src")!)).toContain(
      "/files/attachments/unified_1/5c5c82a0/板书.png",
    );
    expect(document.querySelector("[data-reader-page-total]")).toHaveTextContent("/ 1");
    expect(actions()).not.toContain("layout");
  });

  readerTest("shows a text file as text, never as markup", async () => {
    respond = () => new Response("第一行 <img src=x onerror=alert(1)>");
    openReader(targetOf(row("笔记.txt")));
    expect(await screen.findByText(/第一行 <img src=x/)).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
  });

  const gone: Array<[string, Record<string, unknown> | undefined, number]> = [
    ["the server no longer lists it", { missing: true }, 206],
    ["its original is gone", undefined, 404],
  ];
  for (const [why, mark, status] of gone) readerTest(`says that a file is deleted when ${why}`, async () => {
    respond = () => new Response("", { status });
    openReader(targetOf(row("指导书.pdf", mark)));
    expect(await screen.findByText("这份文件已经删除。")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "指导书.pdf" })).toBeInTheDocument();
    expect(screen.queryByText("图片加载失败。")).toBeNull();
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(0);
    expect(actions()).toEqual([]);
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
    expect(pdf.documents).toHaveLength(0);
  });

  readerTest("opens from its own address, as on a phone or after a refresh", async () => {
    route.bookId = encodeURIComponent(targetOf(row()).bookId);
    route.search = "page=3";
    render(<TmReader />);
    expect(await screen.findByRole("heading", { name: "指导书.pdf" })).toBeInTheDocument();
    await waitFor(() =>
      expect(document.querySelector("[data-reader-page-total]")).toHaveTextContent("/ 9"),
    );
    expect(screen.getByRole("textbox")).toHaveValue("3");
    expect(pathsAsked().some((path) => path.includes("knowledge"))).toBe(false);
  });

  readerTest("says so when a PDF cannot be opened", async () => {
    pdf.fail = true;
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    openReader(targetOf(row()));
    expect(await screen.findByText("这份文档无法打开。")).toBeInTheDocument();
    expect(screen.queryByText("图片加载失败。")).toBeNull();
  });
});
