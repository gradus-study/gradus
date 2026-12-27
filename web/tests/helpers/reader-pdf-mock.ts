// MIT-licensed project file (not derived from DeepTutor sources).
import { vi } from "vitest";

export interface PdfGate {
  promise: Promise<void>;
  resolve: () => void;
}

export interface PdfTestState {
  documents: Array<Record<string, unknown>>;
  fail: boolean;
  getPage: number[];
  rendered: number[];
  cancelled: number;
  numPages: number;
  documentGate: PdfGate | null;
  renderGates: Map<number, PdfGate>;
  gate: () => PdfGate;
}

const pdf = vi.hoisted(() => {
  function gate(): PdfGate {
    let resolve: () => void = () => undefined;
    const promise = new Promise<void>((done) => {
      resolve = done;
    });
    return { promise, resolve };
  }

  return {
    /** Every getDocument() call, so the exact URL and options are inspectable. */
    documents: [] as Array<Record<string, unknown>>,
    fail: false,
    getPage: [] as number[],
    rendered: [] as number[],
    cancelled: 0,
    /** PDF.js's real page count, independent of the catalogue metadata. */
    numPages: 20,
    /** Holding this keeps the document from opening, as on a slow link. */
    documentGate: null as PdfGate | null,
    /** A per-page hold lets a test prove the swap waits for the canvas. */
    renderGates: new Map<number, PdfGate>(),
    gate,
  } satisfies PdfTestState;
});

export function getPdfMock(): PdfTestState {
  return pdf;
}

// Replace PDF.js at the loader boundary only. page-view/ stays
// real, so the test exercises the same windowing, paint signal and page
// rendering the reader uses.
// The file is fetched part by part before pdf.js sees it; `page-view/file-range-retries.spec.tsx` covers that.
export function openPdfFileMock() {
  return {
    openFile: async (_pdfjs: unknown, url: string) => ({
      source: { url },
      isMissing: () => false,
      again() {},
    }),
  };
}

export function pdfjsMock(state: PdfTestState = getPdfMock()) {
  return {
    outputScale: () => 2,
    pdfjsWasmUrl: () => "/pdfjs/wasm/",
    pdfjsCMapUrl: () => "/pdfjs/cmaps/",
    loadPdfjs: async () => ({
      getDocument: (options: Record<string, unknown>) => {
        state.documents.push(options);
        const document = {
          numPages: state.numPages,
          getPage: async (locator: number) => {
            state.getPage.push(locator);
            return {
              cleanup: async () => undefined,
              getViewport: ({ scale }: { scale: number }) => ({
                width: 600 * scale,
                height: 800 * scale,
              }),
              render: () => {
                state.rendered.push(locator);
                const held = state.renderGates.get(locator);
                return {
                  promise: held ? held.promise : Promise.resolve(),
                  cancel: () => {
                    state.cancelled += 1;
                  },
                };
              },
              getTextContent: async () => ({ items: [] }),
            };
          },
        };
        return {
          destroy: async () => undefined,
          promise: state.fail
            ? Promise.reject(new Error("not a PDF"))
            : state.documentGate
              ? state.documentGate.promise.then(() => document)
              : Promise.resolve(document),
        };
      },
      TextLayer: class {
        async render() {}
        cancel() {}
      },
    }),
  };
}
