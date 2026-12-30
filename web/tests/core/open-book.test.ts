// MIT-licensed project file (not derived from DeepTutor sources).
// Opening a book and reading it, with a server that this file plays. First what can go wrong.
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import { encodeReaderAttachmentId } from "../../core/reading/attachment-id";
import { encodeReaderBookId } from "../../core/reading/book-id";
import { openBook, type BookPlace, type PageContent, type Reading } from "../../core/reading/open-book";
import { pass, standInBrowser, type Json } from "./stand-ins";

standInBrowser();

type Answer = () => Response | Promise<Response>;
const json = (body: unknown, status = 200, headers = {}) => new Response(JSON.stringify(body), { status, headers });
const says = (status: number): Answer => () => new Response(null, { status });
const offline: Answer = () => Promise.reject(new TypeError("Failed to fetch"));

/** What the server has, by the last word of the address; `asked` is what was asked of it. */
let server: Record<"books" | "book-catalog" | "files" | "pdf" | "attachment" | "Mine", Answer>;
let reflow: (first: number, count: number, signal: AbortSignal) => Response | Promise<Response>;
let asked: string[];
let row: Json;
const readings: Reading[] = [];
const realFetch = globalThis.fetch;

const block = (page: number) => ({ page, quality: "ok", blocks: [{ id: `b${page}`, html: `<p>Page ${page}</p>` }] });
const pagesFrom = (first: number, count: number) => Array.from({ length: count }, (_, at) => first + at);

beforeEach(() => {
  row = {
    kb_id: "account:kb:Mine", kb_name: "Mine", kb_source: "user",
    document_id: "doc-signals-1", path: "unit/signals.pdf",
    title: "Signals", page_count: 30, ocr: { state: "done", gap_pages: 0 },
  };
  server = {
    books: () => json({ total: 1, items: [row] }),
    "book-catalog": () => json({ source: "none", sections: [] }),
    files: says(206), pdf: says(500), attachment: says(206),
    Mine: () => json({ name: "Mine" }),
  };
  reflow = (first, count) => json({ pages: pagesFrom(first, count).map(block) });
  asked = [];
  globalThis.fetch = (async (input: string, init: RequestInit = {}) => {
    const url = new URL(input, "http://localhost");
    const path = url.pathname;
    asked.push(path.split("/").at(-1)! + (url.searchParams.get("first") ?? ""));
    if (path.endsWith("/reflow-pages")) {
      return reflow(Number(url.searchParams.get("first")), Number(url.searchParams.get("count")), init.signal!);
    }
    const name = path.startsWith("/files/attachments/") ? "attachment"
      : path.includes("/documents/") && path.endsWith("/file") ? "files"
      : path.split("/").at(-1) as keyof typeof server;
    return server[name]();
  }) as typeof fetch;
});
afterEach(() => {
  readings.splice(0).forEach((reading) => reading.close());
  globalThis.fetch = realFetch;
});

const BOOK = encodeReaderBookId("Mine", "unit/signals.pdf", "doc-signals-1");
const file = (filename: string) =>
  encodeReaderAttachmentId({ kind: "file", sessionId: "s1", attachmentId: "a1", filename });
async function open(at: BookPlace = { bookId: BOOK }) {
  const reading = openBook(at);
  readings.push(reading);
  await settle();
  return reading;
}
/** Bodies are read outside of the time that the tests move. */
async function settle(ms = 0) {
  for (let turns = 0; turns < 4; turns += 1) {
    await pass(ms);
    await new Promise((resolve) => setImmediate(resolve));
  }
}
const why = (reading: Reading) => {
  const state = reading.state.get();
  return state.is === "unavailable" ? [state.why, state.canRetry] : state.is;
};
const opened = (reading: Reading) => {
  const state = reading.state.get();
  assert.ok(state.is === "open", JSON.stringify(state));
  return state;
};
/** Follow a page, as an interface does while the page is in view. */
function view(reading: Reading, number: number) {
  const page = reading.page(number);
  const leave = page.subscribe(() => {});
  return { page, leave };
}
const words = ({ text }: PageContent) => typeof text === "object" ? text.blocks[0].html : text;

test("a file that is gone says so, and one that may only be closed to the student says that", async () => {
  server.files = says(404);
  server.Mine = says(200);
  assert.deepEqual(why(await open()), ["deleted", false]);
  server.Mine = says(404);
  assert.deepEqual(why(await open()), ["deletedOrNotAllowed", false]);

  const gone = await open({
    kind: "file", attachment: { kind: "deleted", filename: "notes.pdf" }, page: 3, title: "notes.pdf",
  });
  assert.deepEqual(gone.state.get(), {
    is: "unavailable", title: "notes.pdf", why: "deleted", canRetry: false, downloadUrl: null,
  });
  server.attachment = says(404);
  assert.deepEqual(why(await open({ bookId: file("notes.pdf") })), ["deleted", false]);
});

test("a file that is too large, or that nothing can show, can still be downloaded", async () => {
  server.pdf = says(413);
  const large = await open({ bookId: file("slides.pptx") });
  assert.deepEqual(why(large), ["tooLarge", false]);
  const state = large.state.get();
  assert.match(state.is === "unavailable" ? state.downloadUrl! : "", /slides\.pptx/);
  server.pdf = says(422);
  assert.deepEqual(why(await open({ bookId: file("slides.pptx") })), ["unreadable", false]);
  assert.deepEqual(why(await open({ bookId: file("data.bin") })), ["unreadable", false]);
  assert.deepEqual(why(await open({ bookId: "no such id" })), ["unreadable", false]);
});

test("without a connection, or when the server fails, it can be opened again", async () => {
  server.books = server.files = server.attachment = offline;
  const [book, sent] = [await open({ bookId: BOOK, page: 7 }), await open({ bookId: file("notes.pdf") })];
  assert.deepEqual([why(book), why(sent)], [["offline", true], ["offline", true]]);
  server.books = says(500);
  server.attachment = says(502);
  book.retry();
  sent.retry();
  assert.equal(book.state.get().is, "opening");
  // Pressed twice.
  book.retry();
  await settle();
  assert.deepEqual([why(book), why(sent)], [["failed", true], ["failed", true]]);
  assert.equal(asked.filter((name) => name === "books").length, 2);
  server.books = () => json({ total: 1, items: [row] });
  server.files = server.attachment = says(206);
  book.retry();
  sent.retry();
  await settle();
  assert.equal(opened(book).page, 7);
  assert.equal(opened(sent).title, "notes.pdf");
});

test("the text of a page can be asked for again", async () => {
  reflow = offline;
  const reading = await open();
  const { page } = view(reading, 1);
  await settle(100);
  assert.equal(words(page.get()), "failed");
  assert.match(page.get().imageUrl!, /source-page.*page=1/, "its image is there all the same");
  reflow = (first, count) => json({ pages: pagesFrom(first, count).map(block) });
  reading.retryPage(1);
  assert.equal(words(page.get()), "loading");
  await settle(100);
  assert.equal(words(page.get()), "<p>Page 1</p>");
});

test("a book that is still being read out can be looked at, and its text is asked for again later", async () => {
  row.ocr = { state: "running" };
  reflow = (first, count) =>
    json({ pages: pagesFrom(first, count).map((page) => ({ page, quality: "missing", blocks: [] })) });
  const reading = await open();
  const first = view(reading, 1);
  await settle(100);
  assert.equal(words(first.page.get()), "recognizing");
  assert.match(first.page.get().imageUrl!, /source-page/);
  first.leave();
  reflow = (from, count) => json({ pages: pagesFrom(from, count).map(block) });
  view(reading, 1);
  await settle(100);
  assert.equal(words(first.page.get()), "<p>Page 1</p>");

  // The page asked for again has no text at all, and by now everything has been read out.
  const [empty, other] = [view(reading, 20), view(reading, 28)];
  reflow = (from, count) =>
    json({ pages: pagesFrom(from, count).map((page) => ({ page, quality: "missing", blocks: [] })) });
  await settle(100);
  assert.deepEqual([words(empty.page.get()), words(other.page.get())], ["recognizing", "recognizing"]);
  server.books = offline;
  reading.retryPage(20);
  await settle(100);
  assert.equal(words(empty.page.get()), "recognizing", "nobody could say");
  server.books = () => json({ total: 1, items: [row] });
  row.ocr = { state: "done" };
  await pass(10_000);
  reading.retryPage(20);
  await settle(100);
  assert.equal(words(empty.page.get()), "none");
  other.leave();
  reflow = (from, count) => json({ pages: pagesFrom(from, count).map(block) });
  view(reading, 28);
  // It came along with page 28 when that had not been read out yet.
  const beside = view(reading, 29);
  await settle(100);
  assert.deepEqual([words(other.page.get()), words(beside.page.get())], ["<p>Page 28</p>", "<p>Page 29</p>"]);

  reflow = (from, count) =>
    json({ pages: pagesFrom(from, count).map((page) => ({ page, quality: "missing", blocks: [] })) });
  const { page } = view(await open(), 1);
  await settle(100);
  assert.equal(words(page.get()), "none");
});

const blank = (first: number, count: number) =>
  json({ pages: pagesFrom(first, count).map((page) => ({ page, quality: "missing", blocks: [] })) });

test("looking again at several pages that are being read out asks about the book once", async () => {
  row.ocr = { state: "running" };
  reflow = blank;
  const reading = await open();
  const look = async () => {
    const seen = [1, 2, 3, 4, 5, 6].map((number) => view(reading, number));
    await settle(100);
    assert.ok(seen.every(({ page }) => words(page.get()) === "recognizing"));
    seen.forEach(({ leave }) => leave());
  };
  const timesAsked = () => asked.filter((name) => name === "books").length;
  await look();
  await pass(10_000);
  const before = timesAsked();
  await look();
  assert.equal(timesAsked(), before + 1);
  await look();
  assert.equal(timesAsked(), before + 1, "it has only just been asked");
  await pass(10_000);
  // An answer that failed says nothing, so it does not count.
  server.books = offline;
  await look();
  await look();
  assert.ok(timesAsked() >= before + 3);
});

test("a late answer from before everything was read out does not stay", async () => {
  row.ocr = { state: "running" };
  reflow = blank;
  const reading = await open();
  const first = view(reading, 1);
  await settle(100);
  let arrive = () => {};
  reflow = (from, count) => new Promise((resolve) => { arrive = () => resolve(blank(from, count)); });
  const late = view(reading, 20);
  await settle(100);
  row.ocr = { state: "done" };
  reflow = blank;
  await pass(10_000);
  reading.retryPage(1);
  await settle(100);
  assert.equal(words(first.page.get()), "none", "by now it is known that all has been read out");
  arrive();
  await settle(100);
  assert.equal(words(late.page.get()), "recognizing");
  reflow = (from, count) => json({ pages: pagesFrom(from, count).map(block) });
  reading.retryPage(20);
  await settle(100);
  assert.equal(words(late.page.get()), "<p>Page 20</p>");
});

test("a page that was passed quickly is given up, and its late answer does not show anywhere", async () => {
  const answers: { first: number; signal: AbortSignal; arrive: () => void }[] = [];
  reflow = (first, count, signal) => new Promise((resolve) => {
    answers.push({ first, signal, arrive: () => resolve(json({ pages: pagesFrom(first, count).map(block) })) });
  });
  const reading = await open();
  const passed = view(reading, 1);
  await settle(100);
  passed.leave();
  reading.goTo(20);
  const now = view(reading, 20);
  await settle(100);
  assert.equal(answers[0].signal.aborted, true);
  answers[1].arrive();
  await settle();
  answers[0].arrive();
  await settle();
  assert.equal(words(now.page.get()), "<p>Page 20</p>");
  assert.equal(words(passed.page.get()), "loading");
  assert.equal(opened(reading).page, 20);
});

test("nothing changes after it was closed", async () => {
  let arrive = () => {};
  const slow = () => new Promise<Response>((resolve) => { arrive = () => resolve(json({ total: 1, items: [row] })); });
  server.books = slow;
  const early = await open();
  early.close();
  arrive();
  await settle();
  assert.equal(early.state.get().is, "opening");

  server.books = () => json({ total: 1, items: [row] });
  let signal: AbortSignal | undefined;
  reflow = (first, count, given) => {
    signal = given;
    return new Promise((resolve) => { arrive = () => resolve(json({ pages: pagesFrom(first, count).map(block) })); });
  };
  let arriveOutline = () => {};
  server["book-catalog"] = () => new Promise((resolve) => { arriveOutline = () => resolve(says(404)() as Response); });
  const reading = await open();
  const { page } = view(reading, 1);
  reading.outline.subscribe(() => {});
  await settle(100);
  reading.close();
  arriveOutline();
  await settle(100);
  assert.equal(signal!.aborted, true);
  arrive();
  await settle(100);
  assert.equal(words(page.get()), "loading");
  assert.equal(reading.outline.get().is, "loading");
  const before = asked.length;
  reading.goTo(5);
  reading.retry();
  reading.retryOutline();
  view(reading, 2);
  await settle(100);
  assert.equal(asked.length, before);
  assert.equal(opened(reading).page, 1);
  window.dispatchEvent(new Event("gradus:page-account-left"));
  assert.equal(opened(reading).page, 1);
});

test("another account sees nothing of the book, and writes down no page of it", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "u1" });
  server["book-catalog"] = () => json({
    source: "pdf_outline", sections: [{ title: "Sampling", level: 1, start_page: 3 }],
  });
  const reading = await open();
  const [shown, waiting] = [view(reading, 1), view(reading, 20)];
  reading.outline.subscribe(() => {});
  await settle(100);
  assert.equal(words(shown.page.get()), "<p>Page 1</p>");
  let signal: AbortSignal | undefined;
  let arrive = () => {};
  reflow = (first, count, given) => {
    signal = given;
    return new Promise((resolve) => { arrive = () => resolve(json({ pages: pagesFrom(first, count).map(block) })); });
  };
  const late = view(reading, 12);
  await settle(100);
  const opening = openBook({ bookId: BOOK });
  readings.push(opening);

  // Being asked again who it is changes nothing.
  updateRecoveryPrincipal(null);
  assert.equal(opened(reading).title, "Signals");
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "u2" });
  const gone = { is: "unavailable", title: null, why: "accountChanged", canRetry: false, downloadUrl: null };
  const isCleared = () => {
    assert.deepEqual(reading.state.get(), gone);
    assert.deepEqual(opening.state.get(), gone);
    for (const { page } of [shown, waiting, late]) assert.deepEqual(page.get(), { imageUrl: null, text: "none" });
    assert.deepEqual(reading.outline.get(), { is: "none" });
  };
  isCleared();
  await settle(100);
  assert.equal(signal!.aborted, true);
  arrive();
  const before = asked.length;
  reading.goTo(5);
  reading.retry();
  reading.retryPage(1);
  reading.retryOutline();
  view(reading, 2);
  await settle(100);
  isCleared();
  assert.equal(asked.length, before);
  assert.equal(window.localStorage.getItem(`gradus.reader.position.u1.${BOOK}`), null);
  assert.equal(window.localStorage.getItem(`gradus.reader.position.u2.${BOOK}`), null);
});

test("closing gives up a file that is being converted, and lets go of one that was", async () => {
  const revoked: string[] = [];
  const real = URL.revokeObjectURL;
  URL.revokeObjectURL = (url) => { revoked.push(url); real(url); };
  try {
    server.pdf = () => new Response("%PDF", { headers: { "content-type": "application/pdf" } });
    const reading = await open({ bookId: file("slides.pptx") });
    const { file: shown, views } = opened(reading);
    assert.deepEqual(views, ["original"]);
    assert.equal(shown?.kind, "pdf");
    reading.close();
    await settle();
    assert.deepEqual(revoked, [shown?.url]);
  } finally {
    URL.revokeObjectURL = real;
  }
});

test("a PDF is shown with its opening index, which is asked for in the first look", async () => {
  const addresses: string[] = [];
  const answer = globalThis.fetch;
  globalThis.fetch = (async (input: string, init?: RequestInit) => {
    if (input.includes("/documents/") && input.includes("/file")) addresses.push(input);
    return answer(input, init);
  }) as typeof fetch;
  const shown = async () => opened(await open()).file;

  const plain = await shown();
  assert.doesNotMatch(plain!.url, /opening_index/);
  assert.equal(plain!.kind === "pdf" && plain!.hasOpeningIndex, false);
  server.files = () => new Response("%", { status: 206, headers: { "x-opening-index": "a1" } });
  const indexed = await shown();
  assert.equal(indexed!.kind === "pdf" && indexed!.hasOpeningIndex, true);
  const asksFor = (url: string) => {
    const { pathname, searchParams } = new URL(url, "http://localhost");
    assert.equal(pathname, "/api/knowledge-bases/Mine/documents/doc-signals-1/file");
    return searchParams.get("opening_index");
  };
  assert.deepEqual([indexed!.url, ...addresses].map(asksFor), ["a1", "latest", "latest"]);

  row = { ...row, document_id: "doc-notes-2", path: "unit/notes.md" };
  const notes = opened(await open({ bookId: encodeReaderBookId("Mine", "unit/notes.md", "doc-notes-2") }));
  assert.equal(notes.file, null);
  assert.match(addresses.at(-1)!, /\/documents\/doc-notes-2\/file(?!.*opening_index)/);
});

test("it opens at the page asked for, else where this account stopped", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "u1" });
  const reading = await open({ bookId: BOOK, page: 12 });
  const { file: shown, ...rest } = opened(reading);
  assert.deepEqual(rest, {
    is: "open", title: "Signals", page: 12, pageCount: 30, views: ["text", "original"],
  });
  assert.equal(shown?.kind, "pdf");
  assert.match(shown.url, /knowledge-bases\/Mine\/documents\/doc-signals-1\/file/);
  assert.equal(opened(await open()).page, 1, "only looking a page up is not reading");
  for (const wrong of [0, -1, 1.5, Number.NaN]) reading.goTo(wrong);
  assert.equal(opened(reading).page, 12);
  reading.goTo(99);
  assert.equal(opened(reading).page, 30);
  reading.goTo(14);
  assert.equal(window.localStorage.getItem(`gradus.reader.position.u1.${BOOK}`), "14", "as the older interface keeps it");
  assert.equal(opened(await open()).page, 14);
  assert.equal(opened(await open({ bookId: BOOK, page: 2 })).page, 2);
  row.page_count = 10;
  assert.equal(opened(await open()).page, 10, "the book has become shorter");
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "u2" });
  assert.equal(opened(await open()).page, 1);
});

test("a source opens its book at its page, also past the recorded count", async () => {
  const at = {
    kind: "book" as const,
    library: "Mine",
    document: "unit/signals.pdf",
    documentId: "doc-signals-1",
    title: "signals.pdf",
  };
  assert.equal(opened(await open({ ...at, page: 9 })).title, "Signals");
  const past = opened(await open({ ...at, page: 40 }));
  assert.deepEqual([past.page, past.pageCount], [40, 40]);
  row.page_count = null;
  assert.equal(opened(await open({ ...at, page: 40 })).pageCount, null);
  server.books = () => json({ total: 1, items: [{ ...row, title: "", display_label: "" }] });
  assert.equal(opened(await open()).title, "signals.pdf", "without a title it has its file name, not its path");
  server.books = () => json({ total: 0, items: [] });
  server.Mine = says(200);
  assert.deepEqual(why(await open()), ["deleted", false]);
  server.Mine = says(404);
  assert.deepEqual(why(await open()), ["deletedOrNotAllowed", false]);
  // An opaque document_id absent from the catalog opens as PDF only for application/pdf.
  server.files = () => new Response(null, { status: 206, headers: { "content-type": "application/pdf" } });
  const beyondReading = await open({ bookId: encodeReaderBookId("Mine", "doc-outside-catalog") });
  const beyondCatalog = opened(beyondReading);
  assert.equal(beyondCatalog.title, "doc-outside-catalog");
  assert.equal(beyondCatalog.file?.kind, "pdf");
  const beyondPage = view(beyondReading, 1);
  await settle(100);
  assert.match(beyondPage.page.get().imageUrl!, /source-page\?document_id=doc-outside-catalog&page=1/);
  assert.equal(words(beyondPage.page.get()), "<p>Page 1</p>");
  server.files = () => new Response(null, { status: 206, headers: { "content-type": "application/epub+zip" } });
  const beyondEpub = opened(await open({ bookId: encodeReaderBookId("Mine", "doc-outside-epub") }));
  assert.equal(beyondEpub.title, "doc-outside-epub");
  assert.equal(beyondEpub.file, null);
  server.files = says(206);
  server.Mine = () => json({ name: "Mine" });
  row = { ...row, path: "renamed/moved.pdf", document_id: "doc-signals-1", title: "Moved Signals" };
  server.books = () => json({ total: 1, items: [row] });
  const seenUrls: string[] = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = (async (input: string, init?: RequestInit) => {
    seenUrls.push(String(input));
    return origFetch(input, init);
  }) as typeof fetch;
  try {
    const reopened = opened(await open({
      bookId: encodeReaderBookId("Mine", "renamed/moved.pdf", "doc-signals-1"),
    }));
    assert.equal(reopened.title, "Moved Signals");
    assert.equal(reopened.file?.kind, "pdf");
    assert.match(reopened.file.url, /\/documents\/doc-signals-1\/file/);
    assert.ok(seenUrls.some((url) => url.includes("/documents/doc-signals-1/file?opening_index=latest")));
  } finally {
    globalThis.fetch = origFetch;
  }
  row = { ...row, path: "unit/signals.pdf", title: "TCP/IP" };
  server.books = () => json({ total: 1, items: [row] });
  assert.equal(opened(await open()).title, "TCP/IP");
});

test("pages next to each other come together, and are not asked for twice", async () => {
  const reading = await open();
  for (const number of [1, 2]) view(reading, number);
  await settle(100);
  const next = view(reading, 3);
  await settle(100);
  assert.equal(words(next.page.get()), "<p>Page 3</p>");
  assert.deepEqual(asked.filter((name) => name.startsWith("reflow")), ["reflow-pages1"]);
  // A page that is only held asks for nothing.
  reading.page(25);
  await settle(100);
  assert.equal(asked.filter((name) => name.startsWith("reflow")).length, 1);
});

test("a page followed before the book is open loads once it is", async () => {
  const reading = openBook({ bookId: BOOK });
  readings.push(reading);
  const { page } = view(reading, 1);
  reading.goTo(4);
  await settle(100);
  assert.equal(words(page.get()), "<p>Page 1</p>");
  assert.equal(opened(reading).page, 4);
  assert.equal(opened(await open()).page, 4, "and is where it opens next time");
  const far = openBook({ bookId: BOOK });
  readings.push(far);
  far.goTo(99);
  await settle();
  assert.equal(opened(far).page, 30);
});

test("sent files show what they are: a text, a picture or a PDF", async () => {
  server.attachment = () => new Response("a < b", { status: 200 });
  const text = await open({ bookId: file("notes.txt"), page: 3 });
  const { page } = view(text, 1);
  await settle(100);
  assert.deepEqual([opened(text).views, opened(text).page, opened(text).pageCount], [["text"], 1, 1]);
  assert.match(words(page.get()), /a &lt; b/);
  const picture = opened(await open({ bookId: file("photo.png") }));
  assert.deepEqual([picture.views, picture.file?.kind], [["original"], "image"]);
  const pdf = await open({ bookId: file("notes.pdf") });
  assert.deepEqual([opened(pdf).views, opened(pdf).pageCount], [["original"], null]);
  const first = view(pdf, 1);
  await settle(100);
  assert.match(first.page.get().imageUrl!, /pages\/1/);
  assert.equal(words(first.page.get()), "none");
  assert.deepEqual(asked.filter((name) => name.startsWith("reflow")), []);
});

test("a library document that is no PDF has its text and no images of pages", async () => {
  Object.assign(row, { path: "unit/notes.md" });
  const reading = await open({ bookId: encodeReaderBookId("Mine", "unit/notes.md", "doc-signals-1") });
  const { page } = view(reading, 1);
  await settle(100);
  assert.deepEqual([opened(reading).views, opened(reading).file, page.get().imageUrl], [["text"], null, null]);
});

test("the outline is asked for when it is shown, and again after a failure", async () => {
  server["book-catalog"] = says(500);
  const reading = await open();
  assert.ok(!asked.includes("book-catalog"));
  const { outline } = reading;
  outline.subscribe(() => {});
  await settle();
  assert.deepEqual(outline.get(), { is: "failed" });
  server["book-catalog"] = () => json({
    source: "pdf_outline", page_count: 35, truncated: true,
    sections: [{ title: "Sampling", level: 1, start_page: 3 }, { title: "Aliasing", level: 2, start_page: 5 }],
  });
  reading.retryOutline();
  reading.goTo(6);
  await settle();
  assert.deepEqual(outline.get(), {
    is: "ready", isPartial: true,
    chapters: [{ title: "Sampling", page: 3, sections: [{ title: "Aliasing", page: 5 }] }],
  });
  assert.deepEqual([opened(reading).page, opened(reading).pageCount], [6, 35]);
  // The outline arrives first.
  let arrive = () => {};
  server.books = () => new Promise((resolve) => { arrive = () => resolve(json({ total: 1, items: [row] })); });
  const early = await open();
  early.outline.subscribe(() => {});
  await settle();
  assert.equal(early.outline.get().is, "ready");
  arrive();
  await settle();
  early.goTo(33);
  assert.deepEqual([opened(early).page, opened(early).pageCount], [33, 35]);
  server.books = () => json({ total: 1, items: [row] });
  server["book-catalog"] = says(404);
  const other = await open();
  other.outline.subscribe(() => {});
  await settle();
  assert.deepEqual(other.outline.get(), { is: "none" });
});
