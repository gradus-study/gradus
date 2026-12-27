// MIT-licensed project file (not derived from DeepTutor sources).
// Book pages and the stand-in PDF for mode switch scenarios.

import type { ReaderDataSource, ReaderPage } from '@/lib/reader'

export const PAGES = 28
export const pdf = { opens: Promise.resolve(), paints: Promise.resolve() }

export const pdfFileModule = () => ({
  openFile: async (_pdfjs: unknown, url: string) => ({
    source: { url }, isMissing: () => false, again() {},
  }),
})

export const pdfjsModule = () => ({
  outputScale: () => 1,
  pdfjsWasmUrl: () => '/wasm/',
  pdfjsCMapUrl: () => '/cmaps/',
  loadPdfjs: async () => ({
    getDocument: () => ({
      destroy: async () => undefined,
      promise: pdf.opens.then(() => ({
        numPages: PAGES,
        getPage: async () => ({
          cleanup: async () => undefined,
          getViewport: ({ scale }: { scale: number }) => ({
            width: 600 * scale,
            height: 900 * scale,
          }),
          render: () => ({ promise: pdf.paints, cancel: () => undefined }),
          getTextContent: async () => ({ items: [] }),
        }),
      })),
    }),
    TextLayer: class {
      async render() {}
      cancel() {}
    },
  }),
})

export const PAGE = (id: string): ReaderPage => ({
  id,
  bookId: 'book',
  title: '',
  chapterId: '',
  chapterTitle: '',
  index: Number(id) - 1,
  quality: 'missing',
  blocks: [],
  imageUrl: `/page-${id}.png`,
  reflowPending: true,
})

export function bookSource(originalPdfUrl: string | null): ReaderDataSource {
  return {
    getBook: async id => ({
      id,
      title: 'A book',
      originalPdfUrl: originalPdfUrl && `${originalPdfUrl}?book=${id}`,
    }),
    getToc: async bookId => ({
      bookId,
      pages: Array.from({ length: PAGES }, (_, index) => PAGE(String(index + 1))),
    }),
    getPage: async (_bookId, id) => PAGE(id),
    getReflowPages: async (_bookId, ids) =>
      new Map(
        ids.map(id => {
          const { reflowPending: _pending, ...page } = PAGE(id)
          return [id, { ...page, quality: 'ok', blocks: [{ id: `b${id}`, html: `<p>${id}</p>` }] }]
        })
      ),
  }
}
