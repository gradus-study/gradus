// MIT-licensed project file (not derived from DeepTutor sources).
// The PDF part without any framework, on a page whose layout this file plays.
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { showPdf, type PdfOptions, type PdfView } from "@/page-view/pdf-view";

type Gate = { promise: Promise<void>; open(): void };
const gate = (): Gate => {
  let open = () => {};
  const promise = new Promise<void>((resolve) => { open = resolve; });
  return { promise, open };
};
const pdf = vi.hoisted(() => ({
  pages: 40, asked: [] as Record<string, unknown>[], fails: false, opening: null as Promise<void> | null,
  drawn: [] as number[], cleaned: [] as number[], cancelled: 0, destroyed: 0,
  held: new Map<number, Promise<void>>(), broken: new Set<number>(), scans: new Set<number>(),
  arrived: [] as [number, number][],
  tall: new Map<number, number>(), unit: new Map<number, number>(),
}));
vi.mock("@/page-view/pdfjs", () => ({
  outputScale: () => 2,
  pdfjsWasmUrl: () => "/wasm/",
  pdfjsCMapUrl: () => "/cmaps/",
  loadPdfjs: async () => ({
    PDFDataRangeTransport: class {
      constructor(readonly length: number, readonly initialData: Uint8Array) {}
      onDataRange(begin: number, bytes: Uint8Array) { pdf.arrived.push([begin, bytes.byteLength]); }
      requestDataRange(_begin: number, _end: number) {}
    },
    getDocument: (options: Record<string, unknown>) => {
      pdf.asked.push(options);
      const getPage = async (number: number) => ({
        cleanup: () => void pdf.cleaned.push(number),
        userUnit: pdf.unit.get(number) ?? 1,
        // As in pdf.js, the size is in the unit of the page.
        getViewport: ({ scale }: { scale: number }) => {
          const all = scale * (pdf.unit.get(number) ?? 1);
          return { width: 500 * all, height: (pdf.tall.get(number) ?? 1000) * all };
        },
        render: () => {
          pdf.drawn.push(number);
          const promise = pdf.broken.has(number) ? Promise.reject(new Error("bad page"))
            : pdf.held.get(number) ?? Promise.resolve();
          return { promise, cancel: () => void (pdf.cancelled += 1) };
        },
        getTextContent: async () => ({ items: pdf.scans.has(number) ? [] : [{ str: `Words of ${number}` }] }),
      });
      return {
        destroy: async () => void (pdf.destroyed += 1),
        promise: pdf.fails ? Promise.reject(new Error("not a PDF"))
          : (pdf.opening ?? Promise.resolve()).then(() => ({ numPages: pdf.pages, getPage })),
      };
    },
    TextLayer: class {
      constructor(private readonly given: {
        container: HTMLElement; textContentSource: { items: { str: string }[] };
      }) {}
      async render() {
        this.given.container.append(...this.given.textContentSource.items.map(({ str }) => {
          const span = document.createElement("span");
          span.textContent = str;
          return span;
        }));
      }
      cancel() {}
    },
  }),
}));

const GAP = 16;
const VIEW = 800;
let box: HTMLElement;
let boxWidth: number;
let resized: () => void;
const views: PdfView[] = [];

/** The pages stand below each other, as wide and as tall as their style says. */
const pagesOf = () => [...box.querySelectorAll<HTMLElement>("[data-reader-unit]")];
const px = (value: string) => Number.parseFloat(value) || 0;
function rectOf(element: Element): DOMRect {
  if (element === box) return new DOMRect(0, 0, boxWidth, VIEW);
  const page = element.closest<HTMLElement>("[data-reader-unit]");
  if (!page) return new DOMRect();
  let top = -box.scrollTop;
  for (const one of pagesOf()) {
    if (one === page) break;
    top += px(one.style.height) + GAP;
  }
  const [width, height] = [px(page.style.width), px(page.style.height)];
  return new DOMRect(Math.max(0, (boxWidth - width) / 2) - box.scrollLeft, top, width, height);
}
async function settle(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms + 200);
}
async function show(options: Partial<PdfOptions> = {}) {
  const view = showPdf(box, { url: "/book.pdf", page: 1, ...options });
  views.push(view);
  await settle();
  return view;
}
async function scrollTo(top: number) {
  box.scrollTop = top;
  box.dispatchEvent(new Event("scroll"));
  await settle();
}
const page = (number: number) => box.querySelector<HTMLElement>(`[data-reader-unit="${number}"]`)!;
const canvas = (number: number) => page(number).querySelector("canvas")!;
/** The pages that have a picture in memory now. */
const inMemory = () => pagesOf().filter((one) => (one.querySelector("canvas")?.width ?? 0) > 0)
  .map((one) => Number(one.dataset.readerUnit));

/** The server: a book of ten parts and a bit. `answers` come first, one for each request. */
const LENGTH = 10 * 8192 + 100;
const server = {
  asked: [] as string[], answers: [] as (number | "offline" | "short")[],
  signals: [] as AbortSignal[], totalOverride: null as number | null, hold: null as Promise<void> | null,
  retryAfter: null as number | null,
};
async function serve(_url: string, init: RequestInit): Promise<Response> {
  const range = new Headers(init.headers).get("range")!;
  server.asked.push(range);
  server.signals.push(init.signal!);
  if (server.hold) await server.hold;
  const answer = server.answers.shift() ?? 206;
  if (answer === "offline") throw new TypeError("Failed to fetch");
  if (typeof answer === "number" && answer >= 400) return new Response("no", {
    status: answer,
    headers: server.retryAfter === null ? undefined : { "retry-after": String(server.retryAfter) },
  });
  const [begin, last] = range.slice("bytes=".length).split("-").map(Number);
  const total = server.totalOverride ?? LENGTH;
  const size = Math.min(last + 1, total) - begin - (answer === "short" ? 1 : 0);
  if (answer === 200) return new Response(new Uint8Array(total), { status: 200 });
  return new Response(new Uint8Array(size), {
    status: 206, headers: { "content-range": `bytes ${begin}-${begin + size - 1}/${total}` },
  });
}
/** pdf.js needs a part. */
const need = (begin: number, end = begin + 8192) =>
  (pdf.asked.at(-1)!.range as { requestDataRange(begin: number, end: number): void }).requestDataRange(begin, end);
/** Longer than all attempts for one part take. */
const ALL_ATTEMPTS = 10_000;

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn(serve));
  for (const list of [server.asked, server.answers, server.signals, pdf.arrived]) list.length = 0;
  Object.assign(pdf, { pages: 40, fails: false, opening: null, cancelled: 0, destroyed: 0 });
  Object.assign(server, { totalOverride: null, hold: null, retryAfter: null });
  for (const list of [pdf.asked, pdf.drawn, pdf.cleaned]) list.length = 0;
  for (const set of [pdf.held, pdf.broken, pdf.scans, pdf.tall, pdf.unit]) set.clear();
  box = document.createElement("div");
  document.body.append(box);
  boxWidth = 600;
  Object.defineProperties(box, { clientWidth: { get: () => boxWidth }, clientHeight: { get: () => VIEW } });
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    return rectOf(this);
  });
  vi.stubGlobal("ResizeObserver", class {
    constructor(tell: () => void) { resized = tell; }
    observe() {}
    disconnect() { resized = () => {}; }
  });
});
afterEach(() => {
  views.splice(0).forEach((view) => view.destroy());
  document.body.replaceChildren();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("a file that cannot be opened is failed, and says why in the console", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  pdf.fails = true;
  const view = await show({ page: 3 });
  expect(view.state.get()).toMatchObject({ is: "failed", page: 3, pageCount: null });
  expect(warn).toHaveBeenCalledWith("[pdf] The document could not be opened",
    expect.objectContaining({ message: "not a PDF" }));
});

test("nothing is left once it is destroyed, also when the file comes later", async () => {
  const opening = gate();
  pdf.opening = opening.promise;
  const view = await show();
  const told = vi.fn();
  view.state.subscribe(told);
  view.destroy();
  opening.open();
  await settle();
  expect([told.mock.calls.length, box.childElementCount, pdf.destroyed]).toEqual([0, 0, 1]);
  // Destroyed before pdf.js itself was there.
  showPdf(box, { url: "/other.pdf", page: 1 }).destroy();
  await settle();
  expect(pdf.asked).toHaveLength(1);
});

test("while the file is on its way the picture of the page stands in, then for each page until it is drawn", async () => {
  const opening = gate();
  pdf.opening = opening.promise;
  const second = gate();
  pdf.held.set(7, second.promise);
  const view = await show({ page: 7, pageImage: (number) => `/images/${number}` });
  const images = () => [...box.querySelectorAll("img")].map((image) => image.getAttribute("src"));
  expect([view.state.get().is, images()]).toEqual(["loading", ["/images/7"]]);
  view.goTo(8);
  expect(images()).toEqual(["/images/8"]);
  view.goTo(7);
  opening.open();
  await settle();
  expect(view.state.get()).toMatchObject({ is: "ready", page: 7, pageCount: 40, pageIs: "drawing" });
  expect(images()).toEqual(["/images/6", "/images/7", "/images/8"]);
  second.open();
  await settle();
  expect(view.state.get().pageIs).toBe("drawn");
});

test("a picture that takes its time is shown when it comes, but not over a page that is drawn", async () => {
  const second = gate();
  pdf.held.set(2, second.promise);
  const comes = [gate(), gate()];
  await show({ pageImage: (number) => comes[number - 1].promise.then(() => `/images/${number}`) });
  comes.forEach((one) => one.open());
  await settle();
  expect([page(1).querySelector("img"), page(2).querySelector("img")?.getAttribute("src")]).toEqual([null, "/images/2"]);
  second.open();
  await settle();
  expect(canvas(2).style.visibility).toBe("");
});

test("only the pages near the one being read are drawn, and the far ones are given back", async () => {
  const view = await show();
  expect(pagesOf()).toHaveLength(40);
  expect([pdf.drawn, inMemory()]).toEqual([[1, 2], [1, 2]]);
  view.goTo(20);
  await settle();
  expect(inMemory()).toEqual([19, 20, 21]);
  expect(pdf.drawn).not.toContain(10);
  expect(new Set(pdf.cleaned)).toEqual(new Set([1, 2]));
  // Two pages on, what was read of a page is kept, so it is only drawn again.
  pdf.cleaned.length = 0;
  view.goTo(22);
  await settle();
  expect([inMemory(), pdf.cleaned]).toEqual([[21, 22, 23], []]);
});

test("scrolling says which page is read: the one that fills most of the view", async () => {
  const view = await show();
  const height = px(page(1).style.height);
  await scrollTo(2 * (height + GAP));
  expect(view.state.get().page).toBe(3);
  await scrollTo(3 * (height + GAP) - 600);
  expect(view.state.get().page).toBe(3);
  await scrollTo(3 * (height + GAP) - 100);
  expect(view.state.get().page).toBe(4);
});

test("a page that was asked for stays the current one although others are in view too", async () => {
  // Slides: several fit into the view, and the last ones cannot reach its top.
  for (let number = 1; number <= 40; number += 1) pdf.tall.set(number, 300);
  const view = await show();
  let top = 0;
  Object.defineProperty(box, "scrollTop", {
    configurable: true, get: () => top,
    set: (wanted: number) => { top = Math.min(wanted, 40 * (360 + GAP) - VIEW); },
  });
  for (const number of [39, 40]) {
    view.goTo(number);
    box.dispatchEvent(new Event("scroll"));
    await settle();
    expect(view.state.get().page).toBe(number);
  }
  await scrollTo(top - 400);
  expect(view.state.get().page).toBe(38);
});

test("a page past the end is the last one, and one asked for before the file is there waits", async () => {
  const opening = gate();
  pdf.opening = opening.promise;
  const view = await show({ page: 90 });
  view.goTo(70);
  opening.open();
  await settle();
  expect(view.state.get()).toMatchObject({ page: 40, pageCount: 40 });
  view.goTo(-3);
  expect(view.state.get().page).toBe(1);
});

test("zooming draws again at the new size and keeps the place", async () => {
  const view = await show({ page: 5 });
  expect([page(5).style.width, canvas(5).width]).toEqual(["600px", 1200]);
  await scrollTo(box.scrollTop + 300 + GAP);
  const into = () => -rectOf(page(5)).top / rectOf(page(5)).height;
  const before = into();
  pdf.drawn.length = 0;
  view.zoomTo(1.5);
  await settle();
  expect([page(5).style.width, canvas(5).width, canvas(5).style.width]).toEqual(["900px", 1800, "900px"]);
  expect(into()).toBeCloseTo(before, 3);
  expect(view.state.get()).toMatchObject({ zoom: 1.5, page: 5 });
  expect(pdf.drawn).toEqual([4, 5, 6]);
  view.zoomTo(99);
  expect(view.state.get().zoom).toBe(3);
  view.zoomTo(0);
  expect(view.state.get().zoom).toBe(0.5);
  view.zoomTo(Number.NaN);
  expect(view.state.get().zoom).toBe(0.5);
});

test("a drawing that is out of date is cancelled and does not count", async () => {
  const slow = gate();
  pdf.held.set(1, slow.promise);
  const view = await show();
  pdf.held.set(1, gate().promise);
  view.zoomTo(2);
  await settle();
  expect(pdf.cancelled).toBeGreaterThan(0);
  slow.open();
  await settle();
  expect(view.state.get().pageIs).toBe("drawing");
});

test("a narrower box makes the pages narrower and keeps the place", async () => {
  const view = await show({ page: 5, maxPageWidth: 500 });
  expect(page(5).style.width).toBe("500px");
  await scrollTo(box.scrollTop + 250 + GAP);
  const before = -rectOf(page(5)).top / rectOf(page(5)).height;
  boxWidth = 300;
  resized();
  await settle();
  expect(page(5).style.width).toBe("300px");
  expect(-rectOf(page(5)).top / rectOf(page(5)).height).toBeCloseTo(before, 3);
  expect(view.state.get().page).toBe(5);
});

test("a page above that turns out to be taller does not push away what is read", async () => {
  pdf.tall.set(4, 2000);
  await show({ page: 5 });
  expect(page(4).style.height).toBe("2400px");
  expect(rectOf(page(5)).top).toBe(GAP);
});

test("a page that cannot be drawn says so, and the others go on", async () => {
  pdf.broken.add(2);
  const view = await show({ failedText: "No picture" });
  expect([view.state.get().pageIs, page(2).textContent]).toEqual(["drawn", expect.stringContaining("No picture")]);
  view.goTo(2);
  await settle();
  expect(view.state.get().pageIs).toBe("failed");
  view.goTo(3);
  await settle();
  expect(view.state.get().pageIs).toBe("drawn");
});

test("a scanned page has no text to select", async () => {
  pdf.scans.add(2);
  const view = await show();
  expect(view.state.get().canSelectText).toBe(true);
  view.goTo(2);
  await settle();
  expect(view.state.get().canSelectText).toBe(false);
});

test("a jump with a place marks it and brings it into view", async () => {
  const view = await show();
  const rect = { x0: 0.1, y0: 0.8, x1: 0.5, y1: 0.9 };
  view.goTo(6, [rect]);
  await settle();
  const mark = page(6).querySelector<HTMLElement>(".page-view-mark")!;
  expect([mark.style.left, mark.style.top, mark.style.width]).toEqual(["10%", "80%", "40%"]);
  const top = rectOf(page(6)).top + 0.8 * rectOf(page(6)).height;
  expect(top).toBeGreaterThan(0);
  expect(top).toBeLessThan(VIEW / 2);
  view.goTo(7);
  expect(box.querySelector(".page-view-mark")).toBeNull();
});
