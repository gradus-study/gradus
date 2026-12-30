// MIT-licensed project file (not derived from DeepTutor sources).
// The student's shelf, with a server that this file plays. First what can go wrong.
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import { createLibrary, type Library } from "../../core/library/library";
import { decodeReaderBookId, encodeReaderBookId } from "../../core/reading/book-id";
import { openBook } from "../../core/reading/open-book";
import { pass, standInBrowser, type Json } from "./stand-ins";

standInBrowser();

const PAGE = 100;
const json = (body: unknown, status = 200, headers = {}) => new Response(JSON.stringify(body), { status, headers });
const book = (title: string, over: Json = {}): Json => ({
  book_id: `${over.kb_id ?? "user:kb:Mine"} ${title}`,
  kb_id: "user:kb:Mine", kb_name: "Mine", kb_source: "user",
  document_id: `doc-${title}`, path: `unit/${title}.pdf`,
  title, authors: ["Ada"], page_count: 30, ocr: { state: "done" }, ...over,
});
const shared = (title: string, over: Json = {}) =>
  book(title, { kb_id: "admin:kb:Public", kb_name: "Public", kb_source: "admin", ...over });
const many = (count: number) => Array.from({ length: count }, (_, at) => book(`B${at}`));

let rows: Json[];
let libraries: Json[];
let list: (url: URL, signal: AbortSignal) => Response | Promise<Response>;
let mine: Json[];
let own: () => Response | Promise<Response>;
let save: () => Response | Promise<Response>;
let asked: string[];
const made: Library[] = [];
const realFetch = globalThis.fetch;
const offline = () => Promise.reject(new TypeError("Failed to fetch"));
const listed = (url: URL) => {
  const offset = Number(url.searchParams.get("offset"));
  return json({
    total: rows.length, libraries, items: rows.slice(offset, offset + Number(url.searchParams.get("limit"))),
  });
};
/** An answer that comes when the test says so, or never once the request is given up. */
function held() {
  let release = (_: Response) => {};
  const answer = (_: URL, signal: AbortSignal) => new Promise<Response>((resolve, reject) => {
    release = resolve;
    signal.addEventListener("abort", () => reject(signal.reason));
  });
  return { answer, release: (response: Response) => release(response) };
}

beforeEach(() => {
  rows = [book("Signals"), shared("Systems")];
  libraries = [{ kb_id: "user:kb:Mine", name: "Mine", available: true },
    { kb_id: "admin:kb:Public", name: "Public", available: true }];
  list = listed;
  mine = [{ id: "user:kb:Mine", name: "Mine", source: "user", is_default: true }];
  own = () => json(mine);
  save = () => json({ kb_id: "user:kb:Mine", material_id: "notes.pdf" });
  asked = [];
  globalThis.fetch = (async (input: string, init: RequestInit = {}) => {
    const url = new URL(input, "http://localhost");
    if (url.pathname.endsWith("/kb-catalog/books")) {
      asked.push(url.searchParams.get("q") ?? url.searchParams.get("offset")!);
      return list(url, init.signal ?? new AbortController().signal);
    }
    if (url.pathname.endsWith("/knowledge-bases")) return own();
    if (url.pathname.endsWith("/save")) {
      asked.push(`${init.method} ${url.pathname} ${init.body}`);
      return save();
    }
    return new Response(null, { status: url.pathname.includes("/documents/") && url.pathname.endsWith("/file") ? 206 : 404 });
  }) as typeof fetch;
});
afterEach(() => {
  made.splice(0).forEach((library) => library.close());
  globalThis.fetch = realFetch;
});

async function settle(ms = 0) {
  for (let turns = 0; turns < 4; turns += 1) {
    await pass(ms);
    await new Promise((resolve) => setImmediate(resolve));
  }
}
async function open() {
  const library = createLibrary();
  made.push(library);
  library.shelf.subscribe(() => {});
  await settle();
  return library;
}
const names = (books: readonly { title: string }[]) => books.map(({ title }) => title);
const seen = (library: Library) => {
  const { mine: own, shared: others, isLoaded, isLoading, isOld, problem } = library.shelf.get();
  return { books: names([...own, ...others]), isLoaded, isLoading, isOld, problem };
};

test("without a connection the list stays, and says that it is old", async () => {
  const library = await open();
  list = offline;
  await library.refresh();
  assert.deepEqual(seen(library), {
    books: ["Signals", "Systems"], isLoaded: true, isLoading: false, isOld: true, problem: "offline",
  });
  list = () => json({}, 500);
  await library.refresh();
  assert.deepEqual([seen(library).isOld, seen(library).problem], [true, "failed"]);
  // The connection is back, and nobody has to press anything.
  list = listed;
  rows.push(shared("Circuits"));
  window.dispatchEvent(new Event("online"));
  assert.deepEqual([seen(library).isLoading, seen(library).isOld], [true, true]);
  await settle();
  assert.deepEqual(seen(library), {
    books: ["Signals", "Systems", "Circuits"], isLoaded: true, isLoading: false, isOld: false, problem: null,
  });
});

test("a list that never came is not an empty shelf", async () => {
  list = offline;
  const library = await open();
  assert.deepEqual(seen(library), { books: [], isLoaded: false, isLoading: false, isOld: false, problem: "offline" });
  list = () => json({ detail: "no list", libraries: [] });
  await library.refresh();
  assert.deepEqual([seen(library).isLoaded, seen(library).problem], [false, "failed"]);
  list = listed;
  rows = [];
  await library.refresh();
  assert.deepEqual(seen(library), { books: [], isLoaded: true, isLoading: false, isOld: false, problem: null });
});

test("a server that cannot decide is asked again while the list stays", async () => {
  const library = await open();
  let refusals = 2;
  list = (url) => refusals-- > 0 ? json({}, 503, { "retry-after": "1" }) : listed(url);
  const done = library.refresh();
  await settle();
  assert.deepEqual([seen(library).books.length, seen(library).isLoading], [2, true]);
  await settle(3_000);
  await done;
  assert.deepEqual([seen(library).isLoading, seen(library).problem], [false, null]);
});

test("a library that could not be read is not one without books", async () => {
  const library = await open();
  libraries[1].available = false;
  rows = [book("Signals"), book("Notes")];
  await library.refresh();
  assert.deepEqual(seen(library).books, ["Signals", "Notes", "Systems"]);
  assert.deepEqual(library.shelf.get().unreadLibraries, ["Public"]);
  // Asked once more, it is still kept.
  await library.refresh();
  assert.deepEqual(seen(library).books, ["Signals", "Notes", "Systems"]);
  const found = await library.find("Systems");
  assert.deepEqual(found.unreadLibraries, ["Public"]);
  libraries[1].available = true;
  await library.refresh();
  assert.deepEqual([seen(library).books, library.shelf.get().unreadLibraries], [["Signals", "Notes"], []]);
});

test("another account sees nothing of the one before, also not a late answer", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "ada" });
  const library = await open();
  openBook({ bookId: library.shelf.get().mine[0].id }).close();
  const { bookId } = openBook({ bookId: library.shelf.get().mine[0].id });
  await settle();
  assert.deepEqual(library.shelf.get().recent, [{ id: bookId, title: "Signals" }]);

  const late = held();
  // The server answers although it was told not to.
  list = (url) => late.answer(url, new AbortController().signal);
  void library.refresh();
  list = held().answer;
  const finding = library.find("sig");
  const told: unknown[] = [];
  library.shelf.subscribe(() => told.push([seen(library).books, library.shelf.get().recent]));
  updateRecoveryPrincipal({ enabled: true, authenticated: false });
  assert.deepEqual(told, [[[], []]]);
  assert.deepEqual([seen(library).isLoaded, seen(library).isLoading], [false, false]);
  await assert.rejects(finding, { name: "AbortError" });
  late.release(listed(new URL("http://localhost/?offset=0&limit=9")));
  await settle();
  assert.deepEqual(seen(library).books, []);

  rows = [book("Biology")];
  list = listed;
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "bo" });
  await settle();
  assert.deepEqual([seen(library).books, library.shelf.get().recent], [["Biology"], []]);
  // Whoever comes back finds the own record again.
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "ada" });
  await settle();
  assert.deepEqual(names(library.shelf.get().recent), ["Signals"]);
});

test("a library of the next account that cannot be read shows nothing of one with the same name", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "ada" });
  const library = await open();
  libraries[0].available = false;
  await library.refresh();
  rows = [shared("Systems")];
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "bo" });
  await settle();
  assert.deepEqual([seen(library).books, library.shelf.get().unreadLibraries], [["Systems"], ["Mine"]]);
});

test("asking again who is signed in changes nothing", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "ada" });
  const library = await open();
  updateRecoveryPrincipal(null);
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "ada" });
  await settle();
  assert.equal(seen(library).books.length, 2);
  assert.deepEqual(asked, ["0"]);
});

test("more books come in parts, and a failed part leaves the others", async () => {
  rows = many(2 * PAGE + 20);
  const library = await open();
  assert.deepEqual([seen(library).books.length, library.shelf.get().hasMore], [PAGE, true]);
  list = offline;
  await library.loadMore();
  assert.deepEqual(seen(library), {
    books: names(rows.slice(0, PAGE) as never), isLoaded: true, isLoading: false, isOld: false, problem: "offline",
  });
  list = listed;
  asked = [];
  // The end of the list came into view twice.
  await Promise.all([library.loadMore(), library.loadMore()]);
  // It begins with the last one that is known, to see that nothing has moved.
  assert.deepEqual([seen(library).books.length, asked], [2 * PAGE, [String(PAGE - 1)]]);
  // To refresh does not take away what was loaded.
  await library.refresh();
  assert.equal(seen(library).books.length, 2 * PAGE);
  await library.loadMore();
  assert.deepEqual([seen(library).books.length, library.shelf.get().hasMore], [rows.length, false]);
  asked = [];
  await library.loadMore();
  assert.deepEqual(asked, []);
});

test("a book that was added or deleted between two parts is neither missed nor there twice", async () => {
  rows = many(PAGE + 20);
  const library = await open();
  rows.splice(3, 1);
  await library.loadMore();
  assert.deepEqual(seen(library).books, names(rows as never));
  rows = many(2 * PAGE);
  await library.refresh();
  rows.unshift(book("First"));
  await library.loadMore();
  assert.deepEqual(seen(library).books, names(rows as never));
});

test("one deleted and another added leave the count as it was, and still nothing is missed", async () => {
  rows = many(PAGE + 20);
  const library = await open();
  rows.splice(3, 1);
  rows.push(book("Last"));
  await library.loadMore();
  assert.deepEqual(seen(library).books, names(rows as never));
});

test("a list that changes while it is read in several parts is read again, but not for ever", async () => {
  rows = many(3 * PAGE + 50);
  const library = await open();
  await library.loadMore();
  await library.loadMore();
  assert.equal(seen(library).books.length, 3 * PAGE);
  // Between the first and the second part of a refresh, a book goes and another one comes.
  let changes = 1;
  list = (url) => {
    const answer = listed(url);
    if (changes-- > 0) rows = [...rows.slice(1), book("Last")];
    return answer;
  };
  asked = [];
  await library.refresh();
  assert.deepEqual(seen(library).books, names(rows.slice(0, 3 * PAGE) as never));
  assert.deepEqual(asked, ["0", String(2 * PAGE - 1), "0", String(2 * PAGE - 1)]);
  // Only the count changes, the seam does not.
  changes = 1;
  list = (url) => {
    const answer = listed(url);
    if (changes-- > 0) rows = [...rows, book("Another")];
    return answer;
  };
  asked = [];
  await library.refresh();
  assert.equal(asked.length, 4);

  list = (url) => {
    const answer = listed(url);
    rows = rows.slice(1);
    return answer;
  };
  asked = [];
  await library.refresh();
  assert.equal(asked.length, 8);
  assert.deepEqual([seen(library).isLoading, seen(library).problem], [false, null]);
});

test("more of an old list brings a new list", async () => {
  rows = many(PAGE + 20);
  const library = await open();
  list = offline;
  await library.refresh();
  list = listed;
  rows[0] = book("Changed");
  await library.loadMore();
  assert.deepEqual([seen(library).books, seen(library).isOld], [names(rows as never), false]);
});

test("nothing is asked for while nobody follows the shelf", async () => {
  const library = createLibrary();
  made.push(library);
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "ada" });
  await settle();
  assert.deepEqual(asked, []);
});

test("a refresh while more books are coming brings those too", async () => {
  rows = many(PAGE + 20);
  const library = await open();
  list = held().answer;
  const more = library.loadMore();
  const next = held();
  let wanted = new URL("http://localhost/");
  list = (url, signal) => next.answer(wanted = url, signal);
  const refreshed = library.refresh();
  await settle();
  assert.deepEqual([seen(library).isLoading, seen(library).problem], [true, null]);
  list = listed;
  next.release(listed(wanted));
  await Promise.all([more, refreshed]);
  assert.equal(seen(library).books.length, rows.length);
});

test("a refresh takes the place of an older one", async () => {
  const library = await open();
  const late = held();
  list = (url) => late.answer(url, new AbortController().signal);
  const first = library.refresh();
  list = listed;
  rows = [book("New")];
  await library.refresh();
  late.release(json({ total: 1, libraries, items: [book("Late")] }));
  await first;
  await settle();
  assert.deepEqual(seen(library).books, ["New"]);
});

test("a book on the shelf has what a student is shown, and opens with its document id", async () => {
  rows = [
    book("4G", { display_label: "4G: The Road", authors: ["unknown", " Ada "], ocr: { state: "running" }, page_count: null }),
    book("", { path: "week 1/lecture.pptx", authors: [], ocr: { state: "failed" } }),
    book("Being sent", { document_id: null, path: null, file_name: "x.pdf", ocr: { state: "queued" } }),
    book("Left out", { ocr: { state: "excluded" } }),
    shared("Granted", { kb_id: "account:u2:kb:Public" }),
  ];
  const library = await open();
  const { mine: own, shared: others } = library.shelf.get();
  assert.deepEqual(own, [
    {
      id: encodeReaderBookId("Mine", "unit/4G.pdf", "doc-4G"), title: "4G: The Road", authors: ["Ada"],
      pageCount: null, isMine: true, reading: "recognizing",
    },
    {
      id: encodeReaderBookId("Mine", "week 1/lecture.pptx", "doc-"), title: "lecture.pptx", authors: [],
      pageCount: 30, isMine: true, reading: "failed",
    },
  ]);
  assert.deepEqual(others.map(({ id, isMine, reading }) => [id, isMine, reading]), [
    [encodeReaderBookId("account:u2:kb:Public", "unit/Granted.pdf", "doc-Granted"), false, "ready"],
  ]);
  assert.equal(decodeReaderBookId(own[0].id)?.documentId, "doc-4G");
  const reading = openBook({ bookId: own[0].id });
  await settle();
  assert.equal(reading.state.get().is, "open");
  reading.close();
});

test("books that are still on their way are counted, so that the shelf does not look empty", async () => {
  const coming = (state: string) => book(state, { document_id: null, path: null, file_name: "x.pdf", ocr: { state } });
  rows = [coming("queued"), coming("running"), coming("failed"), coming("excluded")];
  const library = await open();
  assert.deepEqual([seen(library).books, library.shelf.get().comingBooks], [[], 2]);
  rows = [book("Signals", { ocr: { state: "running" } })];
  await library.refresh();
  assert.equal(library.shelf.get().comingBooks, 0);
});

test("finding: a new search takes the place of the one before, and a failure says why", async () => {
  const library = await open();
  list = held().answer;
  const first = library.find("sig");
  const outcome = assert.rejects(first, { name: "AbortError" });
  list = listed;
  const found = await library.find("  signals ");
  await outcome;
  assert.equal(asked.at(-1), "signals");
  assert.deepEqual([names(found.books), found.hasMore, found.unreadLibraries], [["Signals", "Systems"], false, []]);
  assert.equal(found.books[0].isMine, true);

  asked = [];
  assert.deepEqual((await library.find("   ")).books, []);
  assert.deepEqual(asked, []);
  list = offline;
  await assert.rejects(library.find("x"), { name: "FindError", why: "offline" });
  list = () => json({}, 500);
  await assert.rejects(library.find("x"), { name: "FindError", why: "failed" });
  // It has nothing to do with the shelf.
  assert.deepEqual([seen(library).problem, seen(library).isOld], [null, false]);
  list = held().answer;
  const leaving = new AbortController();
  const left = assert.rejects(library.find("x", leaving.signal), { name: "AbortError" });
  leaving.abort();
  await left;
  rows = many(PAGE + 1);
  list = listed;
  assert.equal((await library.find("x".repeat(300))).hasMore, true);
  assert.equal(asked.pop(), "x".repeat(200));
});

const FILE = { sessionId: "s 1", attachmentId: "a1" };
test("a file that was sent is kept in the student's own library, and can be opened", async () => {
  const library = await open();
  asked = [];
  rows.push(book("notes", { path: "notes.pdf" }));
  assert.deepEqual(
    await library.keep(FILE),
    { bookId: encodeReaderBookId("Mine", "notes.pdf") },
  );
  await settle();
  assert.deepEqual(asked, ['POST /files/attachments/s%201/a1/save undefined', "0"]);
  assert.ok(seen(library).books.includes("notes"));
});

test("a file that cannot be kept says why", async () => {
  const library = await open();
  asked = [];
  const answers: [number, string][] = [[404, "gone"], [403, "notAllowed"], [409, "notAllowed"], [503, "failed"], [500, "failed"]];
  for (const [status, problem] of answers) {
    save = () => json({}, status);
    assert.deepEqual(await library.keep(FILE), { problem }, String(status));
  }
  save = offline;
  assert.deepEqual(await library.keep(FILE), { problem: "offline" });
  const attempts = asked.length;
  // A library shared with the student may be the default of its owner.
  mine = [{ id: "admin:kb:Public", name: "Public", source: "admin", is_default: true, read_only: true },
    { id: "account:u2:kb:X", name: "X", source: "user", is_default: true, assigned: true }];
  save = () => json({ kb_id: "account:bo:kb:Created", material_id: "notes.pdf" });
  assert.deepEqual(
    await library.keep(FILE),
    { bookId: encodeReaderBookId("Created", "notes.pdf") },
  );
  assert.equal(asked.length, attempts + 2);
});

test("a file is not kept for another account, nor after closing", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "ada" });
  const library = await open();
  asked = [];
  // The save request comes although nobody waits for it any more.
  const late = held();
  save = () => late.answer(new URL("http://localhost/"), new AbortController().signal);
  const early = assert.rejects(library.keep(FILE), { name: "AbortError" });
  await settle();
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "bo" });
  late.release(json({ kb_id: "user:kb:Mine", material_id: "notes.pdf" }));
  await early;
  await settle();
  assert.equal(asked.length, 2);

  const saving = held();
  save = () => saving.answer(new URL("http://localhost/"), new AbortController().signal);
  const second = assert.rejects(library.keep(FILE), { name: "AbortError" });
  await settle();
  library.close();
  saving.release(json({ kb_id: "user:kb:Mine", material_id: "notes.pdf" }));
  await second;
  await settle();
  assert.equal(asked.length, 3);
  await assert.rejects(library.keep(FILE), { name: "AbortError" });
  assert.equal(asked.length, 3);
});

test("what was read last comes first, and a book that is gone leaves", async () => {
  const library = await open();
  assert.deepEqual(library.shelf.get().recent, []);
  const [own, other] = [library.shelf.get().mine[0].id, library.shelf.get().shared[0].id];
  for (const bookId of [own, other, own]) {
    const reading = openBook({ bookId });
    await settle(10);
    reading.close();
  }
  assert.deepEqual(library.shelf.get().recent, [{ id: own, title: "Signals" }, { id: other, title: "Systems" }]);
  // Another page of this browser that is opened later knows it too.
  assert.deepEqual(names((await open()).shelf.get().recent), ["Signals", "Systems"]);

  const fetching = globalThis.fetch;
  globalThis.fetch = (async (input: string, init?: RequestInit) =>
    input.includes("/documents/") && input.includes("/file") ? new Response(null, { status: 404 })
      : input.includes("/api/knowledge-bases/") ? json({ name: "Mine" }, 200)
      : fetching(input, init)) as typeof fetch;
  const gone = openBook({ bookId: own });
  await settle();
  assert.equal(gone.state.get().is, "unavailable");
  gone.close();
  assert.deepEqual(names(library.shelf.get().recent), ["Systems"]);
});

test("a record that cannot be read is no record, and a long one is cut", async () => {
  window.localStorage.setItem("gradus.reader.recent.anonymous", '[{"id":1},null,{"id":"kb1.x"}]');
  const library = await open();
  assert.deepEqual(library.shelf.get().recent, []);
  rows = many(25);
  await library.refresh();
  for (const { id } of library.shelf.get().mine) openBook({ bookId: id }).close();
  assert.deepEqual(library.shelf.get().recent, []);
  for (const { id } of library.shelf.get().mine) {
    const reading = openBook({ bookId: id });
    await settle();
    reading.close();
  }
  assert.equal(library.shelf.get().recent.length, 20);
  assert.equal(library.shelf.get().recent[0].title, "B24");
});

test("a broken record or a full browser does not get in the way of reading", async () => {
  window.localStorage.setItem("gradus.reader.recent.anonymous", '[{"id":');
  const library = await open();
  assert.deepEqual(library.shelf.get().recent, []);
  const [first, second] = [library.shelf.get().mine[0].id, library.shelf.get().shared[0].id];
  const read = async (bookId: string) => {
    const reading = openBook({ bookId });
    await settle();
    assert.equal(reading.state.get().is, "open");
    reading.close();
  };
  await read(first);
  assert.deepEqual(names(library.shelf.get().recent), ["Signals"]);
  window.localStorage.setItem = () => { throw new DOMException("Full", "QuotaExceededError"); };
  await read(second);
  assert.deepEqual(names(library.shelf.get().recent), ["Signals"]);
});

test("a closed library changes nothing any more", async () => {
  const library = await open();
  library.close();
  list = offline;
  await library.refresh();
  await library.loadMore();
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "bo" });
  window.dispatchEvent(new Event("online"));
  await settle();
  assert.deepEqual([asked, seen(library).problem], [["0"], null]);
  await assert.rejects(library.find("x"), { name: "AbortError" });
});
