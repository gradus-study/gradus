// MIT-licensed project file (not derived from DeepTutor sources).
// Canvas sizing, page units, and wheel zoom.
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
