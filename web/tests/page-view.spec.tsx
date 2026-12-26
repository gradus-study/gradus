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

/** Select from the words of one page to those of another. */
function selectWords(from: number, to = from) {
  const [first, last] = [from, to].map((number) => page(number).querySelector(".textLayer span")!.firstChild!);
  const range = document.createRange();
  range.setStart(first, 0);
  range.setEnd(last, last.textContent!.length);
  const { left, top } = rectOf(page(from));
  range.getClientRects = () => [new DOMRect(left + 60, top + 120, 300, 24)] as unknown as DOMRectList;
  const selection = document.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
  document.dispatchEvent(new Event("selectionchange"));
}
const point = (type: string, x: number, y: number, over: PointerEventInit = {}) => {
  const event = new MouseEvent(type, { clientX: x, clientY: y, bubbles: true, cancelable: true });
  return Object.assign(event, { pointerId: 1, isPrimary: true, pointerType: "touch", ...over });
};

test("words selected with the mouse are told when the button is let go", async () => {
  const view = await show();
  box.dispatchEvent(point("pointerdown", 60, 120));
  selectWords(1);
  await settle(1_000);
  expect(view.selection.get()).toBeNull();
  window.dispatchEvent(point("pointerup", 360, 140));
  await settle();
  const chosen = view.selection.get()!;
  expect(chosen).toMatchObject({ page: 1, text: "Words of 1", rects: [{ x0: 0.1, y0: 0.1, x1: 0.6 }] });
  expect(chosen.on).toMatchObject({ left: 60, top: 120, width: 300 });
  // The button that stands beside it goes with the page.
  await scrollTo(50);
  expect(view.selection.get()!.on.top).toBe(70);
  document.getSelection()!.removeAllRanges();
  document.dispatchEvent(new Event("selectionchange"));
  expect(view.selection.get()).toBeNull();
});

test("words selected with the handles of a phone are told once they rest", async () => {
  const view = await show();
  box.dispatchEvent(point("pointerdown", 60, 120));
  // The system takes the finger for its own handles.
  box.dispatchEvent(point("pointercancel", 60, 120));
  selectWords(1);
  await vi.advanceTimersByTimeAsync(100);
  expect(view.selection.get()).toBeNull();
  await settle(300);
  expect(view.selection.get()!.text).toBe("Words of 1");
  view.clearSelection();
  expect([view.selection.get(), document.getSelection()!.rangeCount]).toEqual([null, 0]);
});

test("a selection over two pages has all the words and the place on the first", async () => {
  const view = await show();
  selectWords(1, 2);
  await settle(300);
  expect(view.selection.get()).toMatchObject({ page: 1, text: expect.stringMatching(/Words of 1.*Words of 2/) });
});

test("what is selected outside of the book is not told", async () => {
  const view = await show();
  const other = document.createElement("p");
  other.textContent = "Something else";
  document.body.append(other);
  document.getSelection()!.selectAllChildren(other);
  document.dispatchEvent(new Event("selectionchange"));
  await settle(300);
  expect(view.selection.get()).toBeNull();
  view.clearSelection();
  expect(document.getSelection()!.toString()).toBe("Something else");
});

const drag = (from: [number, number], to: [number, number], on: Element = box) => {
  on.dispatchEvent(point("pointerdown", ...from));
  box.dispatchEvent(point("pointermove", ...to));
  box.dispatchEvent(point("pointerup", ...to));
};

test("a frame is drawn only after it was turned on, and its corners can be moved", async () => {
  const view = await show();
  drag([60, 120], [300, 600], page(1));
  expect(view.selection.get()).toBeNull();
  view.selectArea(true);
  expect(view.state.get().isSelectingArea).toBe(true);
  drag([300, 600], [60, 120], page(1));
  expect(view.selection.get()).toMatchObject({
    page: 1, text: null, rects: [{ x0: 0.1, y0: 0.1, x1: 0.5, y1: 0.5 }],
  });
  expect(view.selection.get()!.on).toMatchObject({ left: 60, top: 120, width: 240, height: 480 });
  const corner = box.querySelector('[data-corner="se"]')!;
  drag([300, 600], [360, 720], corner);
  expect(view.selection.get()!.rects).toEqual([{ x0: 0.1, y0: 0.1, x1: 0.6, y1: 0.6 }]);
  // It stays where it is on the page.
  view.zoomTo(2);
  expect(view.selection.get()!.rects[0].x1).toBe(0.6);
  view.selectArea(false);
  expect([view.selection.get(), box.querySelector(".page-view-frame")]).toEqual([null, null]);
});

test("a frame ends at the edge of its page, and a tap is not one", async () => {
  const view = await show();
  view.selectArea(true);
  drag([300, 600], [900, 5_000], page(1));
  expect(view.selection.get()!.rects[0]).toMatchObject({ x0: 0.5, y0: 0.5, x1: 1, y1: 1 });
  view.clearSelection();
  drag([300, 600], [301, 601], page(1));
  expect([view.selection.get(), box.querySelector(".page-view-frame")]).toEqual([null, null]);
});

test("a tap elsewhere, also on another page, leaves the frame as it is", async () => {
  const view = await show();
  view.selectArea(true);
  drag([60, 120], [300, 600], page(1));
  const before = view.selection.get();
  await scrollTo(800);
  const [there] = view.selection.get()!.rects;
  drag([200, 700], [200, 700], page(2));
  drag([200, 700], [203, 702], page(2));
  expect(view.selection.get()).toMatchObject({ page: 1, rects: [there] });
  expect(there).toEqual(before!.rects[0]);
  expect(page(1).querySelector(".page-view-frame")).not.toBeNull();
  // Drawn there, it belongs there.
  drag([200, 750], [400, 790], page(2));
  expect(view.selection.get()!.page).toBe(2);
  expect(page(2).querySelector(".page-view-frame")).not.toBeNull();
});

test("a second finger gives up only the drag, and the frame from before is back", async () => {
  const view = await show();
  view.selectArea(true);
  const second = () => page(1).dispatchEvent(point("pointerdown", 400, 400, { pointerId: 2, isPrimary: false }));
  const start = (x: number, y: number, on: Element = page(1)) => {
    on.dispatchEvent(point("pointerdown", x, y));
    box.dispatchEvent(point("pointermove", 200, 300));
    second();
    box.dispatchEvent(point("pointerup", 200, 300));
  };
  start(60, 120);
  expect([view.selection.get(), box.querySelector(".page-view-frame")]).toEqual([null, null]);
  drag([60, 120], [300, 600], page(1));
  const before = view.selection.get();
  start(500, 700);
  expect(view.selection.get()).toEqual(before);
  start(300, 600, box.querySelector('[data-corner="se"]')!);
  expect(view.selection.get()).toEqual(before);
  expect(box.querySelector<HTMLElement>(".page-view-frame")!.style.width).toBe("40%");
  // At rest it is not touched either.
  second();
  expect(view.selection.get()).toEqual(before);
});

const touch = (type: string, ...at: [number, number][]) => Object.assign(
  new Event(type, { bubbles: true, cancelable: true }),
  { touches: at.map(([clientX, clientY]) => ({ clientX, clientY })) },
);

test("two fingers zoom around the point between them, and it is drawn when they leave", async () => {
  const view = await show();
  pdf.drawn.length = 0;
  box.dispatchEvent(touch("touchstart", [200, 400], [400, 400]));
  const at = (400 - rectOf(page(1)).top) / rectOf(page(1)).height;
  const move = touch("touchmove", [100, 400], [500, 400]);
  box.dispatchEvent(move);
  expect([move.defaultPrevented, view.state.get().zoom, page(1).style.width]).toEqual([true, 2, "1200px"]);
  expect((400 - rectOf(page(1)).top) / rectOf(page(1)).height).toBeCloseTo(at, 3);
  await settle();
  expect(pdf.drawn).toEqual([]);
  box.dispatchEvent(touch("touchend", [100, 400]));
  await settle();
  expect(pdf.drawn).toContain(1);
  // One finger scrolls as ever.
  const one = touch("touchmove", [100, 300]);
  box.dispatchEvent(one);
  expect(one.defaultPrevented).toBe(false);
});

test("two fingers zoom again although the words below them were laid anew meanwhile", async () => {
  const view = await show();
  const zoom = async (from: number, to: number) => {
    const at = page(1).querySelector(".textLayer span")!;
    // A finger goes on telling the element where it came down, also after that has left the page.
    at.dispatchEvent(touch("touchstart", [200, 400], [200 + from, 400]));
    await settle();
    at.dispatchEvent(touch("touchmove", [200, 400], [200 + to, 400]));
    at.dispatchEvent(touch("touchend", [200, 400]));
    at.dispatchEvent(touch("touchend"));
  };
  await zoom(100, 150);
  // Down again before the first drawing at the new size is done.
  await zoom(100, 120);
  await settle();
  expect(view.state.get()).toMatchObject({ zoom: expect.closeTo(1.8, 5), pageIs: "drawn" });
  await zoom(100, 50);
  await settle();
  expect(view.state.get()).toMatchObject({ zoom: expect.closeTo(0.9, 5), pageIs: "drawn" });
});

test("a page is drawn with no more pixels than a browser can hold", async () => {
  const view = await show({ zoom: 3 });
  boxWidth = 1_400;
  resized();
  await settle();
  const { width, height, style } = canvas(1);
  expect(style.width).toBe("4200px");
  expect(width * height).toBeLessThanOrEqual(16_777_216);
  expect(width / height).toBeCloseTo(0.5, 2);
  view.zoomTo(0.5);
  await settle();
  // Small enough for twice the density.
  expect(canvas(1).width).toBe(1_400);
});

test("words are laid in the unit that the page itself names", async () => {
  pdf.unit.set(1, 2);
  await show();
  const factor = () => page(1).querySelector<HTMLElement>(".textLayer")!.style.getPropertyValue("--total-scale-factor");
  // 600 px for 500 points of twice the size.
  expect(Number(factor())).toBeCloseTo(1.2, 5);
});

test("the wheel zooms with ctrl, unless the interface does that by itself", async () => {
  const wheel = () => new WheelEvent("wheel", { deltaY: -100, ctrlKey: true, bubbles: true, cancelable: true });
  const view = await show();
  box.dispatchEvent(wheel());
  expect(view.state.get().zoom).toBe(1.25);
  box.dispatchEvent(new WheelEvent("wheel", { deltaY: -100, bubbles: true }));
  expect(view.state.get().zoom).toBe(1.25);
  view.destroy();
  const quiet = await show({ hasGestures: false });
  const event = wheel();
  box.dispatchEvent(event);
  expect([quiet.state.get().zoom, event.defaultPrevented]).toEqual([1, false]);
});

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
  const view = views.at(-1)!;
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

test("an image that comes late is not covered by a sheet that pdf.js has not finished, or never will", async () => {
  const [slow, late] = [gate(), gate()];
  pdf.held.set(1, slow.promise);
  pdf.broken.add(2);
  const view = await show({ pageImage: (number) => late.promise.then(() => `/images/${number}`) });
  late.open();
  await settle();
  for (const number of [1, 2]) {
    expect(page(number).querySelector("img")).not.toBeNull();
    expect(canvas(number).style.visibility).toBe("hidden");
  }
  slow.open();
  await settle();
  expect([view.state.get().pageIs, canvas(1).style.visibility]).toEqual(["drawn", ""]);
});
