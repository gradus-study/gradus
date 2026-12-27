// MIT-licensed project file (not derived from DeepTutor sources).
// Area selection frames and touch gestures.
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { showPdf, type PdfOptions, type PdfView } from "@/page-view/pdf-view";
import {
  dragSelection,
  pointerPoint,
  touchEvent,
} from "@/tests/helpers/page-view-selection";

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


const drag = (from: [number, number], to: [number, number], on: Element = box) =>
  dragSelection(from, to, box, on);
const point = pointerPoint;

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

const touch = touchEvent;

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
