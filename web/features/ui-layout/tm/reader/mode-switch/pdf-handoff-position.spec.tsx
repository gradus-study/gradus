// MIT-licensed project file (not derived from DeepTutor sources).
// Reading position around PDF scroll and page boundaries.
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { initI18n } from '@/i18n/init'
import type {
  ReaderCatalogToc,
  ReaderDataSource,
  ReaderLayoutMode,
  ReaderPage,
  ReaderViewMode,
} from '@/lib/reader'

import { ReaderScreen } from '../ReaderScreen'
import { assertNoReaderWrites } from '@/tests/helpers/reader-mode-switch'

// The file is fetched part by part before pdf.js sees it; `page-view.spec.tsx` covers that.
vi.mock('@/page-view/pdf-file', () => ({
  openFile: async (_pdfjs: unknown, url: string) => ({
    source: { url }, isMissing: () => false, again() {},
  }),
}))

vi.mock('@/page-view/pdfjs', () => ({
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
}))

initI18n('en')

const PAGES = 28
const VIEW = 800
const pdf = { opens: Promise.resolve(), paints: Promise.resolve() }
/** What a page is as tall as, by what it shows; images are measured when they decode. */
let heights: { waiting: number; text: number; image: (page: number) => number; pdf: number }
const observers = new Set<FakeIntersectionObserver>()
const resizers = new Set<(entries: []) => void>()

const SCROLLERS = '[data-reader-scroll], [data-reader-pdf-surface]'
const ROWS = '[data-reader-page-id], [data-reader-unit]'

/** jsdom has no layout: the rows of a column are stacked, as the browser does. */
function rowHeight(row: HTMLElement): number {
  if (row.dataset.readerUnit) return heights.pdf
  if (row.classList.contains('tm-reader-page-placeholder-text')) return heights.waiting
  if (row.classList.contains('tm-reader-page-slot-reflow')) return heights.text
  return heights.image(Number(row.dataset.readerPageId))
}
function rowsOf(scroller: Element): HTMLElement[] {
  return [...scroller.querySelectorAll<HTMLElement>(ROWS)]
}
const offsets = new WeakMap<Element, number>()
function contentHeight(scroller: Element): number {
  return rowsOf(scroller).reduce((sum, row) => sum + rowHeight(row), 0)
}
function scrollTopOf(scroller: Element): number {
  const limit = Math.max(0, contentHeight(scroller) - VIEW)
  const top = Math.min(offsets.get(scroller) ?? 0, limit)
  offsets.set(scroller, top)
  return top
}
function setScrollTop(scroller: Element, value: number) {
  const before = scrollTopOf(scroller)
  offsets.set(scroller, Math.max(0, value))
  if (scrollTopOf(scroller) === before) return
  requestAnimationFrame(() => scroller.dispatchEvent(new Event('scroll')))
}
function boxOf(element: HTMLElement): DOMRect {
  if (element.matches(SCROLLERS)) return new DOMRect(0, 0, 600, VIEW)
  const scroller = element.closest(SCROLLERS)
  const row = element.closest<HTMLElement>(ROWS)
  if (!scroller || !row) return new DOMRect(0, 0, 0, 0)
  let top = -scrollTopOf(scroller)
  for (const item of rowsOf(scroller)) {
    if (item === row) break
    top += rowHeight(item)
  }
  return new DOMRect(0, top, 600, rowHeight(row))
}

class FakeIntersectionObserver {
  private readonly seen = new Map<Element, boolean>()
  private readonly margin: number
  constructor(
    private readonly callback: IntersectionObserverCallback,
    options?: IntersectionObserverInit
  ) {
    this.margin = Number.parseFloat(options?.rootMargin ?? '0') || 0
    observers.add(this)
  }
  observe(element: Element) {
    this.seen.set(element, false)
  }
  disconnect() {
    observers.delete(this)
  }
  look() {
    const entries: IntersectionObserverEntry[] = []
    for (const [target, was] of this.seen) {
      const { top, bottom } = target.getBoundingClientRect()
      const isIntersecting = bottom > -this.margin && top < VIEW + this.margin
      if (isIntersecting === was) continue
      this.seen.set(target, isIntersecting)
      entries.push({ target, isIntersecting } as unknown as IntersectionObserverEntry)
    }
    if (entries.length) this.callback(entries, this as unknown as IntersectionObserver)
  }
}

/** Frames and answers until nothing more is on its way. */
async function settle() {
  for (let turn = 0; turn < 6; turn += 1) {
    await act(async () => {
      await new Promise(resolve => requestAnimationFrame(resolve))
      for (const resized of [...resizers]) resized([])
      for (const observer of [...observers]) observer.look()
      await new Promise(resolve => setTimeout(resolve, 15))
    })
  }
}

const PAGE = (id: string): ReaderPage => ({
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

function bookSource(originalPdfUrl: string | null): ReaderDataSource {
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

const reported: string[] = []
const saved: string[] = []

async function open({
  page,
  mode = 'reflow',
  layout = 'scroll',
  compact = false,
  pdfUrl = null,
  file = false,
  catalog,
}: {
  page: number
  mode?: ReaderViewMode
  layout?: ReaderLayoutMode
  compact?: boolean
  pdfUrl?: string | null
  /** A file the learner sent, whose PDF is on screen from the start. */
  file?: boolean
  /** The chapter tree, asked for when the contents are opened. */
  catalog?: Promise<ReaderCatalogToc>
}) {
  const dataSource: ReaderDataSource = {
    ...bookSource(pdfUrl),
    presentsFiles: file,
    ...(catalog ? { getTocCatalog: () => catalog } : {}),
  }
  const reader = (bookId: string, startPage: number) => (
    <ReaderScreen
      bookId={bookId}
      dataSource={dataSource}
      initialPageId={String(startPage)}
      userId="learner"
      compact={compact}
      modeStore={{ load: () => mode, save: () => undefined }}
      layoutStore={{ load: () => layout, save: () => undefined }}
      positionStore={{ load: () => null, save: (_user, _book, id) => void saved.push(id) }}
      fontSizeStore={{ load: () => 100, save: () => undefined }}
      onPageChange={id => void reported.push(id)}
    />
  )
  const { rerender } = render(reader('book', page))
  await settle()
  reported.length = 0
  saved.length = 0
  /** The address names another book; the reader stays mounted. */
  return async (bookId: string, startPage: number) => {
    rerender(reader(bookId, startPage))
    await settle()
  }
}

const scroller = () => document.querySelector<HTMLElement>('[data-reader-scroll]')!
const surface = () => document.querySelector<HTMLElement>('[data-reader-pdf-surface]')!
const shownPage = () => (screen.getByLabelText('Page number') as HTMLInputElement).value
/** The page under the top edge of the column on screen, and how far into it that edge is. */
function reading(column = scroller()) {
  const row = rowsOf(column).find(item => item.getBoundingClientRect().bottom > 1)!
  const { top, height } = row.getBoundingClientRect()
  return { page: row.dataset.readerPageId ?? row.dataset.readerUnit, into: -top / height }
}
async function press(name: RegExp) {
  fireEvent.click(screen.getByRole('button', { name }))
  await settle()
}
const toggleMode = () => press(/^Current: (reflowed|original)/)
const toggleLayout = () => press(/^Current: (scrolling|one page)/)
/** As a learner does it: the wheel first, then the column moves. */
async function wheel(column: HTMLElement, by: number) {
  fireEvent.wheel(column)
  setScrollTop(column, scrollTopOf(column) + by)
  await settle()
}
function expectNothingWritten() {
  assertNoReaderWrites(reported, saved)
}

beforeEach(() => {
  heights = { waiting: 640, text: 700, image: () => 1000, pdf: 950 }
  pdf.opens = Promise.resolve()
  pdf.paints = Promise.resolve()
  reported.length = 0
  saved.length = 0
  vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(private readonly callback: (entries: []) => void) {}
      observe() {
        resizers.add(this.callback)
      }
      disconnect() {
        resizers.delete(this.callback)
      }
    }
  )
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: HTMLElement
  ) {
    return boxOf(this)
  })
  Object.defineProperties(HTMLElement.prototype, {
    scrollTop: {
      configurable: true,
      get() {
        return this.matches(SCROLLERS) ? scrollTopOf(this) : 0
      },
      set(value: number) {
        if (this.matches(SCROLLERS)) setScrollTop(this, value)
      },
    },
    scrollHeight: {
      configurable: true,
      get() {
        return this.matches(SCROLLERS) ? contentHeight(this) : 0
      },
    },
    clientHeight: {
      configurable: true,
      get() {
        return this.matches(SCROLLERS) ? VIEW : 0
      },
    },
    scrollTo: {
      configurable: true,
      value(options: ScrollToOptions) {
        if (this.matches(SCROLLERS)) setScrollTop(this, options.top ?? 0)
      },
    },
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  for (const name of ['scrollTop', 'scrollHeight', 'clientHeight', 'scrollTo']) {
    Reflect.deleteProperty(HTMLElement.prototype, name)
  }
  observers.clear()
  resizers.clear()
})

const PDF_BOOK = { page: 20, pdfUrl: '/book.pdf' }

describe('switching the view of a PDF book', () => {

  it('goes back to the text at the top edge of the PDF, not at the page counted there', async () => {
    await open(PDF_BOOK)
    await toggleMode()
    await wheel(surface(), heights.pdf * 2.8)
    // The PDF counts the page that covers most of the view.
    expect(shownPage()).toBe('23')
    await toggleMode()
    expect(reading().page).toBe('22')
    expect(reading().into).toBeCloseTo(0.8, 1)
    expect(shownPage()).toBe('22')
    await toggleMode()
    expect(reading(surface()).page).toBe('22')
    expect(reading(surface()).into).toBeCloseTo(0.8, 1)
    expect(shownPage()).toBe('22')
  })

  it('keeps the last page, which cannot reach the top edge of the PDF', async () => {
    heights.pdf = 300
    await open({ ...PDF_BOOK, page: PAGES })
    await toggleMode()
    expect(scroller()).toBeNull()
    expect(shownPage()).toBe(String(PAGES))
    await toggleMode()
    expect(shownPage()).toBe(String(PAGES))
    expectNothingWritten()
  })

  it.each([
    ['nothing before it', async () => {}],
    // A tap, a key or a pinch comes first and scrolls nothing itself.
    ['a tap before it', async () => void fireEvent.pointerDown(surface())],
  ])('does not take a new page size for scrolling (%s)', async (_name, first) => {
    await open(PDF_BOOK)
    await wheel(scroller(), heights.text * 0.7)
    await toggleMode()
    const { into } = reading(surface())
    reported.length = saved.length = 0
    await first()
    // Zooming and resizing give the pages another height and put the place back.
    heights.pdf = 1100
    setScrollTop(surface(), heights.pdf * (19 + into))
    await settle()
    expect(shownPage()).toBe('20')
    expectNothingWritten()
    await wheel(surface(), 10)
    expect(shownPage()).toBe('21')
  })

  it('keeps the place in the page when the contents arrive as the PDF takes over', async () => {
    let paint = () => {}
    let arrive: (catalog: ReaderCatalogToc) => void = () => {}
    pdf.paints = new Promise(resolve => (paint = resolve))
    const catalog = new Promise<ReaderCatalogToc>(resolve => (arrive = resolve))
    await open({ ...PDF_BOOK, mode: 'original', catalog })
    await wheel(scroller(), 400)
    await press(/contents/i)
    const { into } = reading()

    // Outside act, React leaves time between a commit and its effects, as in a
    // browser. The painted page is reported in the frame that falls in there.
    const environment = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
    const frames: FrameRequestCallback[] = []
    const nextFrame = window.requestAnimationFrame
    const pause = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))
    const committed = new MutationObserver(() => {
      committed.disconnect()
      // A page counts as painted two frames after its bitmap is done.
      while (frames.length) frames.shift()!(performance.now())
      vi.stubGlobal('requestAnimationFrame', nextFrame)
    })
    environment.IS_REACT_ACT_ENVIRONMENT = false
    try {
      vi.stubGlobal('requestAnimationFrame', (frame: FrameRequestCallback) => frames.push(frame))
      paint()
      await pause(60)
      expect(frames).not.toHaveLength(0)
      committed.observe(document.body, { subtree: true, childList: true, attributes: true })
      arrive({
        pageCount: PAGES,
        chapters: [{ id: 'c1', title: 'One', startPage: 1, endPage: PAGES, sections: [] }],
      } as unknown as ReaderCatalogToc)
      await pause(400)
    } finally {
      environment.IS_REACT_ACT_ENVIRONMENT = true
    }
    expect(scroller()).toBeNull()
    expect(shownPage()).toBe('20')
    expect(reading(surface()).page).toBe('20')
    expect(reading(surface()).into).toBeCloseTo(into, 1)
  })
})
