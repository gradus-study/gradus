// MIT-licensed project file (not derived from DeepTutor sources).
// Shared preparation for the PDF page-view tests.

import type { PdfOptions, PdfView } from "@/page-view/pdf-view";
import { afterEach, beforeEach, vi } from "vitest";

type Gate = { promise: Promise<void>; open(): void };

export const gate = (): Gate => {
  let open = () => {};
  const promise = new Promise<void>((resolve) => { open = resolve; });
  return { promise, open };
};

export const pdf = {
  pages: 40, asked: [] as Record<string, unknown>[], fails: false, opening: null as Promise<void> | null,
  drawn: [] as number[], cleaned: [] as number[], cancelled: 0, destroyed: 0,
  held: new Map<number, Promise<void>>(), broken: new Set<number>(), scans: new Set<number>(),
  arrived: [] as [number, number][],
  tall: new Map<number, number>(), unit: new Map<number, number>(),
};

export const pdfjsModule = () => ({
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
});

export const pageView = {
  box: document.createElement("div"),
  boxWidth: 600,
  resized: () => {},
  views: [] as PdfView[],
};
export const GAP = 16;
export const VIEW = 800;

/** The pages stand below each other, as wide and as tall as their style says. */
export const pagesOf = () => [...pageView.box!.querySelectorAll<HTMLElement>("[data-reader-unit]")];
export const px = (value: string) => Number.parseFloat(value) || 0;
export function rectOf(element: Element): DOMRect {
  if (element === pageView.box) return new DOMRect(0, 0, pageView.boxWidth, VIEW);
  const page = element.closest<HTMLElement>("[data-reader-unit]");
  if (!page) return new DOMRect();
  let top = -pageView.box!.scrollTop;
  for (const one of pagesOf()) {
    if (one === page) break;
    top += px(one.style.height) + GAP;
  }
  const [width, height] = [px(page.style.width), px(page.style.height)];
  return new DOMRect(Math.max(0, (pageView.boxWidth - width) / 2) - pageView.box!.scrollLeft, top, width, height);
}
export async function settle(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms + 200);
}
export async function show(options: Partial<PdfOptions> = {}) {
  const { showPdf } = await import("@/page-view/pdf-view");
  const view = showPdf(pageView.box!, { url: "/book.pdf", page: 1, ...options });
  pageView.views.push(view);
  await settle();
  return view;
}
export async function scrollTo(top: number) {
  pageView.box!.scrollTop = top;
  pageView.box!.dispatchEvent(new Event("scroll"));
  await settle();
}
export const page = (number: number) =>
  pageView.box!.querySelector<HTMLElement>(`[data-reader-unit="${number}"]`)!;
export const canvas = (number: number) => page(number).querySelector("canvas")!;

/** The server: a book of ten parts and a bit. `answers` come first, one for each request. */
export const LENGTH = 10 * 8192 + 100;
export const server = {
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

export function setupPageView() {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn(serve));
  for (const list of [server.asked, server.answers, server.signals, pdf.arrived]) list.length = 0;
  Object.assign(pdf, { pages: 40, fails: false, opening: null, cancelled: 0, destroyed: 0 });
  Object.assign(server, { totalOverride: null, hold: null, retryAfter: null });
  for (const list of [pdf.asked, pdf.drawn, pdf.cleaned]) list.length = 0;
  for (const set of [pdf.held, pdf.broken, pdf.scans, pdf.tall, pdf.unit]) set.clear();
  pageView.box.replaceChildren();
  pageView.box.scrollTop = 0;
  pageView.box.scrollLeft = 0;
  document.body.append(pageView.box);
  pageView.boxWidth = 600;
  Object.defineProperties(pageView.box, {
    clientWidth: { configurable: true, get: () => pageView.boxWidth },
    clientHeight: { configurable: true, get: () => VIEW },
  });
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    return rectOf(this);
  });
  vi.stubGlobal("ResizeObserver", class {
    constructor(tell: () => void) { pageView.resized = tell; }
    observe() {}
    disconnect() { pageView.resized = () => {}; }
  });
}
export function cleanupPageView() {
  pageView.views.splice(0).forEach((view) => view.destroy());
  document.body.replaceChildren();
  vi.useRealTimers();
  vi.unstubAllGlobals();
}

export const pointerPoint = (
  type: string,
  x: number,
  y: number,
  over: PointerEventInit = {},
) => {
  const event = new MouseEvent(type, {
    clientX: x,
    clientY: y,
    bubbles: true,
    cancelable: true,
  });
  return Object.assign(event, {
    pointerId: 1,
    isPrimary: true,
    pointerType: "touch",
    ...over,
  });
};

export function dragSelection(
  from: [number, number],
  to: [number, number],
  box: HTMLElement,
  on: Element = box,
) {
  on.dispatchEvent(pointerPoint("pointerdown", ...from));
  box.dispatchEvent(pointerPoint("pointermove", ...to));
  box.dispatchEvent(pointerPoint("pointerup", ...to));
}

beforeEach(setupPageView);
afterEach(cleanupPageView);
