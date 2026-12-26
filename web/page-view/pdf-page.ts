// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/reading/PdfPage.tsx.
import { loadPdfjs, outputScale, type PdfDocument } from "./pdfjs";

/** `drawing` also says that the last drawing is out of date. */
export type Drawing = "drawing" | "drawn" | "failed";

export interface PageOptions {
  image?(): string | null | Promise<string | null>;
  failedText?: string;
  /** What `drawing`, `hasText` or `ratio` say has changed. */
  onChange(): void;
  /** The page turned out to have another shape. `resize` gives it that shape. */
  onShape(resize: () => void): void;
}

/** One page: its picture, the words over it that can be selected, and what lies on top. */
export interface PdfPage {
  readonly element: HTMLElement;
  drawing: Drawing;
  /** Null while nobody knows it. */
  hasText: boolean | null;
  /** The height follows the shape of the page, or `ratio` (height / width) while nobody knows it. */
  resize(width: number, ratio: number): void;
  /** Draw it at its size, again if it is drawn. Before there is a file, only its image is shown. */
  draw(doc: PdfDocument | null): void;
  /** What it needs cannot be had now. Should that come after all, the drawing still goes on. */
  stuck(): void;
  /** Give back the picture. The page keeps its size, so nothing moves. */
  clear(): void;
  /** Give back what pdf.js keeps of the page: tens of MB for a scan. */
  forget(): void;
}

/**
 * Two frames cover the commit of the drawing and the next paint. Tabs in the background get no
 * frames, so there a short time is enough: the picture is on the canvas already.
 */
function afterPaint(): Promise<void> {
  return new Promise((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
    setTimeout(resolve, 120);
  });
}

/** What Safari on iPhone and iPad can hold; a larger canvas stays white there, without an error. */
const MOST_PIXELS = 4096 * 4096;

const isCancelled = (error: unknown) =>
  (error as { name?: string } | null)?.name === "RenderingCancelledException";

export function createPage(number: number, options: PageOptions): PdfPage {
  const element = document.createElement("div");
  element.className = "page-view-page";
  element.dataset.readerUnit = String(number);
  const canvas = document.createElement("canvas");
  const words = document.createElement("div");
  words.className = "textLayer";
  element.append(words);

  let image: HTMLImageElement | null = null;
  let message: HTMLElement | null = null;
  let width = 0;
  let ratio: number | null = null;
  let fallback = 1;
  let giveUp = () => {};
  /** Only a page that was read is given back; asking for another would load it. */
  let forget = () => {};

  function resize(nextWidth: number, nextFallback = fallback): void {
    [width, fallback] = [nextWidth, nextFallback];
    element.style.width = `${width}px`;
    element.style.height = `${Math.round(width * (ratio ?? fallback))}px`;
    // Until it is drawn anew, the old picture is stretched.
    Object.assign(canvas.style, { width: element.style.width, height: element.style.height });
  }

  function change(drawing: Drawing, hasText = page.hasText): void {
    if (drawing === page.drawing && hasText === page.hasText) return;
    if (drawing === "failed") canvas.style.visibility = "hidden";
    if (drawing === "drawn") removeMessage();
    [page.drawing, page.hasText] = [drawing, hasText];
    options.onChange();
  }

  function showImage(): void {
    if (image) return;
    const shown = image = document.createElement("img");
    shown.alt = "";
    shown.addEventListener("error", () => {
      shown.remove();
      showMessage();
    });
    const put = (url: string | null) => {
      if (!url || image !== shown || page.drawing === "drawn") return;
      shown.src = url;
      element.prepend(shown);
      // What pdf.js has drawn so far is a white sheet over it.
      canvas.style.visibility = "hidden";
      removeMessage();
    };
    const url = options.image?.() ?? null;
    if (url instanceof Promise) url.then(put, () => {});
    else put(url);
  }

  function removeMessage(): void {
    message?.remove();
    message = null;
  }
  /** Only when there is nothing at all to see. */
  function showMessage(): void {
    if (page.drawing !== "failed" || message || image?.isConnected || !options.failedText) return;
    message = document.createElement("p");
    message.className = "page-view-failed";
    message.textContent = options.failedText;
    element.append(message);
  }

  async function read(doc: PdfDocument, isOver: () => boolean, stops: (() => void)[]): Promise<void> {
    const pdfjs = await loadPdfjs();
    const read = await doc.getPage(number);
    // It waits for a cancelled drawing to settle before it frees anything.
    forget = () => void read.cleanup();
    if (isOver()) return;
    const base = read.getViewport({ scale: 1 });
    if (base.width > 0 && base.height / base.width !== ratio) {
      ratio = base.height / base.width;
      options.onShape(() => resize(width));
    }
    const scale = width / base.width;
    const viewport = read.getViewport({ scale });

    async function drawPicture(): Promise<void> {
      const dpr = Math.min(outputScale(), Math.sqrt(MOST_PIXELS / (viewport.width * viewport.height)));
      // pdf.js starts with a white sheet: until it is done, the image is the better picture.
      canvas.style.visibility = image?.isConnected ? "hidden" : "";
      words.before(canvas);
      canvas.width = Math.floor(viewport.width * dpr);
      canvas.height = Math.floor(viewport.height * dpr);
      // `canvas` only, never alongside `canvasContext`: pdf.js does not support both.
      const task = read.render({
        canvas, viewport, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined,
      });
      stops.push(() => task.cancel());
      await task.promise;
      if (isOver()) return;
      canvas.style.visibility = "";
      await afterPaint();
      if (!isOver()) change("drawn");
    }
    async function layWords(): Promise<void> {
      const content = await read.getTextContent();
      // Else two runs could both write, and one would wipe the words of the other.
      if (isOver()) return;
      words.replaceChildren();
      // pdf.js sizes the words with this; without it all of them are tiny. `viewport` has the unit
      // of the page in it already.
      words.style.setProperty("--total-scale-factor", String(scale * read.userUnit));
      const layer = new pdfjs.TextLayer({ textContentSource: content, container: words, viewport });
      stops.push(() => layer.cancel());
      await layer.render();
      if (!isOver()) {
        change(page.drawing, content.items.some((item) => "str" in item && item.str.trim() !== ""));
      }
    }
    // Side by side: some embedded browsers draw the page but never say that they have, and the
    // words must not wait for that. One may also fail without the other.
    const [picture] = await Promise.allSettled([drawPicture(), layWords()]);
    if (picture.status === "rejected") throw picture.reason;
  }

  const page: PdfPage = {
    element,
    drawing: "drawing",
    hasText: null,
    resize,
    draw(doc) {
      giveUp();
      removeMessage();
      showImage();
      change("drawing");
      if (!doc || width <= 0) return;
      let isOver = false;
      const stops: (() => void)[] = [];
      giveUp = () => {
        isOver = true;
        for (const stop of stops.splice(0)) stop();
      };
      read(doc, () => isOver, stops).catch((error: unknown) => {
        if (isOver || isCancelled(error)) return;
        change("failed");
        showMessage();
      });
    },
    stuck() {
      if (page.drawing !== "drawing") return;
      change("failed");
      showMessage();
    },
    clear() {
      giveUp();
      giveUp = () => {};
      canvas.width = canvas.height = 0;
      canvas.remove();
      words.replaceChildren();
      image?.remove();
      image = null;
      removeMessage();
      change("drawing");
    },
    forget: () => {
      forget();
      forget = () => {};
    },
  };
  return page;
}
