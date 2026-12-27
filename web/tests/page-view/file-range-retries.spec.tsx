// MIT-licensed project file (not derived from DeepTutor sources).
// PDF range loading, retry, and cancellation behavior.
import { expect, test, vi } from "vitest";

import {
  LENGTH, canvas, dragSelection, gate, page, pageView, pdf, scrollTo, server,
  settle, show,
} from "@/tests/helpers/page-view";

vi.mock("@/page-view/pdfjs", async () => {
  const { pdfjsModule } = await import("@/tests/helpers/page-view");
  return pdfjsModule();
});

/** pdf.js needs a part. */
const need = (begin: number, end = begin + 8192) =>
  (pdf.asked.at(-1)!.range as { requestDataRange(begin: number, end: number): void }).requestDataRange(begin, end);
/** Longer than all attempts for one part take. */
const ALL_ATTEMPTS = 10_000;
const drag = (from: [number, number], to: [number, number], on: Element = box) =>
  dragSelection(from, to, box, on);
test("the file is read in small parts and not ahead", async () => {
  await show();
  // 8 KB parts: page 1 of a large scan after 5–6 s instead of 11–12 s with the default of 64 KB.
  expect(pdf.asked[0]).toMatchObject({ rangeChunkSize: 8192, disableAutoFetch: true, disableStream: true });
  // The first part tells the length, and pdf.js gets it: it is not fetched twice.
  expect(server.asked).toEqual(["bytes=0-8191"]);
  expect(vi.mocked(fetch).mock.calls[0][1]).toMatchObject({ cache: "no-store" });
  expect(pdf.asked[0].range).toMatchObject({ length: LENGTH, initialData: { byteLength: 8192 } });
  need(8192);
  await settle();
  expect([server.asked, pdf.arrived]).toEqual([["bytes=0-8191", "bytes=8192-16383"], [[8192, 8192]]]);
});

const box = pageView.box;

test("a file that comes with an opening index is read in larger parts", async () => {
  await show({ hasOpeningIndex: true });
  expect(server.asked).toEqual(["bytes=0-65535"]);
  expect(pdf.asked[0]).toMatchObject({ rangeChunkSize: 65536, disableAutoFetch: true });
});

test("at most six parts are in flight, and queued parts are cancelled with the file", async () => {
  await show();
  const held = gate();
  server.hold = held.promise;
  for (let begin = 8192; begin < 8192 * 9; begin += 8192) need(begin);
  await Promise.resolve();
  expect(server.asked).toHaveLength(7);
  const view = pageView.views.at(-1)!;
  view.destroy();
  expect(server.signals.slice(1).every((signal) => signal.aborted)).toBe(true);
  held.open();
  await settle();
});

test("a Retry-After response is waited out, and a little more", async () => {
  await show();
  server.retryAfter = 5;
  server.answers.push(503);
  need(8192);
  await settle(5_000);
  expect(server.asked).toHaveLength(2);
  await settle(2_000);
  expect(server.asked).toHaveLength(3);
});

test("a changed total length discards the old file and opens the new version", async () => {
  const view = await show();
  view.selectArea(true);
  drag([60, 120], [300, 600], page(1));
  expect(view.selection.get()).not.toBeNull();
  server.totalOverride = LENGTH + 100;
  need(8192);
  await settle();
  expect(view.state.get()).toMatchObject({ is: "ready", pageCount: 40 });
  // Asked about now, it would mean another place.
  expect(view.selection.get()).toBeNull();
  expect(pdf.destroyed).toBe(1);
  expect(server.asked).toEqual(["bytes=0-8191", "bytes=8192-16383", "bytes=0-8191"]);
});

test("a file that is another one each time is given up", async () => {
  const view = await show();
  for (let time = 1; time <= 4; time += 1) {
    expect(view.state.get().is).toBe("ready");
    server.totalOverride = LENGTH + time;
    need(8192);
    await settle();
  }
  expect(view.state.get().is).toBe("failed");
});

test("a file that could not be opened offline is opened when the connection is back", async () => {
  const onLine = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  server.answers.push("offline", "offline", "offline", "offline");
  const view = await show();
  await settle(ALL_ATTEMPTS);
  expect(view.state.get().is).toBe("failed");
  onLine.mockRestore();
  window.dispatchEvent(new Event("online"));
  await settle();
  expect(view.state.get().is).toBe("ready");
});

test.each(["never answers", "stops in the middle"])("a server that %s is asked again after a while", async (how) => {
  await show();
  vi.mocked(fetch).mockImplementationOnce((_url, init) => {
    server.asked.push("silent");
    const { signal } = init!;
    if (how === "never answers") return new Promise((_, reject) => signal!.addEventListener("abort", () => reject(signal!.reason)));
    const body = new ReadableStream({
      start(controller) {
        controller.enqueue(new Uint8Array(100));
        signal!.addEventListener("abort", () => controller.error(signal!.reason));
      },
    });
    return Promise.resolve(new Response(body, { status: 206, headers: { "content-range": `bytes 8192-16383/${LENGTH}` } }));
  });
  need(8192);
  await settle(19_000);
  expect(server.asked).toEqual(["bytes=0-8191", "silent"]);
  await settle(3_000);
  expect(server.asked).toEqual(["bytes=0-8191", "silent", "bytes=8192-16383"]);
  expect(pdf.arrived).toEqual([[8192, 8192]]);
});

test("a server without parts sends the whole file, and a file of the browser is left to pdf.js", async () => {
  server.answers.push(200);
  await show();
  expect((pdf.asked[0].data as ArrayBuffer).byteLength).toBe(LENGTH);
  await show({ url: "blob:converted" });
  expect([pdf.asked[1].url, server.asked.length]).toEqual(["blob:converted", 1]);
});

test("a part that does not come is asked for again, and nobody has to do anything", async () => {
  const waiting = gate();
  pdf.held.set(1, waiting.promise);
  const view = await show();
  server.answers.push(503, "offline", "short");
  need(8192);
  await settle(ALL_ATTEMPTS);
  expect([server.asked.length, pdf.arrived, view.state.get().pageIs]).toEqual([5, [[8192, 8192]], "drawing"]);
});

test("once the attempts are used up the page is failed; retry asks anew and draws it", async () => {
  const waiting = gate();
  pdf.held.set(3, waiting.promise);
  const view = await show({ page: 3, failedText: "cannot" });
  server.answers.push(503, 503, 503, 503);
  need(8192);
  await settle(ALL_ATTEMPTS);
  expect(view.state.get()).toMatchObject({ is: "ready", page: 3, pageIs: "failed" });
  expect([server.asked.length, page(3).textContent]).toEqual([5, "Words of 3cannot"]);
  expect(page(2).textContent).toBe("Words of 2");
  // It does not go on asking.
  await settle(60_000);
  expect(server.asked).toHaveLength(5);

  view.retry();
  expect(view.state.get().pageIs).toBe("drawing");
  await settle();
  expect([server.asked.length, pdf.arrived]).toEqual([6, [[8192, 8192]]]);
  waiting.open();
  await settle();
  expect([view.state.get().pageIs, page(3).textContent]).toEqual(["drawn", "Words of 3"]);
});

test("a page that was failed is drawn when its part arrives after all", async () => {
  const waiting = gate();
  pdf.held.set(1, waiting.promise);
  const view = await show({ failedText: "cannot" });
  server.answers.push(503, 503, 503, 503);
  need(8192);
  await settle(ALL_ATTEMPTS);
  expect([view.state.get().pageIs, canvas(1).style.visibility]).toEqual(["failed", "hidden"]);
  waiting.open();
  await settle();
  expect([view.state.get().pageIs, canvas(1).style.visibility]).toEqual(["drawn", ""]);
  expect(page(1).textContent).toBe("Words of 1");
});

test("what was given up is fetched when the browser is online again, or another page needs it", async () => {
  await show();
  const offline = async () => {
    server.answers.push("offline", "offline", "offline", "offline");
    need(8192);
    await settle(ALL_ATTEMPTS);
    pdf.arrived.length = 0;
  };
  await offline();
  window.dispatchEvent(new Event("online"));
  await settle();
  expect(pdf.arrived).toEqual([[8192, 8192]]);
  await offline();
  await scrollTo(5000);
  expect(pdf.arrived).toEqual([[8192, 8192]]);
  const { length } = server.asked;
  window.dispatchEvent(new Event("online"));
  await settle();
  expect(server.asked).toHaveLength(length);
});

test.each([403, 404])("the answer %i ends the file at once, before and after it is open", async (status) => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
  server.answers.push(status);
  const view = await show();
  await settle(ALL_ATTEMPTS);
  expect([view.state.get().is, server.asked.length]).toEqual(["failed", 1]);
  // Retry opens the file anew.
  view.retry();
  expect(view.state.get().is).toBe("loading");
  await settle();
  expect(view.state.get()).toMatchObject({ is: "ready", pageIs: "drawn" });
  pdf.held.set(9, gate().promise);
  view.goTo(9);
  server.answers.push(status);
  need(8192);
  await settle(ALL_ATTEMPTS);
  expect([server.asked.length, pdf.destroyed]).toEqual([3, 1]);
  expect(view.state.get()).toMatchObject({ is: "failed", page: 9, pageIs: "failed" });
});

test("who is not signed in any more goes to the login page, and nothing is asked again", async () => {
  await show();
  const place = { pathname: "/reader", search: "", hash: "", href: "http://localhost/reader", origin: "http://localhost" };
  vi.stubGlobal("location", place);
  server.answers.push(401);
  need(8192);
  await settle(ALL_ATTEMPTS);
  expect([place.href, server.asked.length]).toEqual([expect.stringContaining("/login"), 2]);
});

test("a part that is missing while the file opens fails the file", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  pdf.opening = gate().promise;
  const view = await show();
  server.answers.push(503, 503, 503, 503);
  need(8192);
  await settle(ALL_ATTEMPTS);
  expect([view.state.get().is, pdf.destroyed, warn.mock.calls.length]).toEqual(["failed", 1, 1]);
});

test("closing the book ends the requests and the waits", async () => {
  const first = await show();
  server.answers.push(503);
  need(8192);
  await settle();
  first.destroy();
  expect(vi.getTimerCount()).toBe(0);
  // One that is on its way, and one that was given up a moment ago.
  const second = await show();
  vi.mocked(fetch).mockImplementationOnce((_url, init) => new Promise((_resolve, reject) => {
    init!.signal!.addEventListener("abort", () => reject(init!.signal!.reason));
    server.signals.push(init!.signal!);
  }));
  need(8192);
  await settle();
  second.destroy();
  await settle();
  expect([server.signals.at(-1)!.aborted, vi.getTimerCount()]).toEqual([true, 0]);
  const { length } = server.asked;
  await settle(ALL_ATTEMPTS);
  window.dispatchEvent(new Event("online"));
  expect([server.asked.length, pdf.arrived]).toEqual([length, []]);
});
