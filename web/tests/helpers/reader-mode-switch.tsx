// MIT-licensed project file (not derived from DeepTutor sources).
// Shared layout and reader setup for mode switch scenarios.

import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, vi } from 'vitest'

import { initI18n } from '@/i18n/init'
import type { ReaderCatalogToc, ReaderDataSource, ReaderLayoutMode, ReaderViewMode } from '@/lib/reader'

import { bookSource, pdf } from './reader-mode-switch-mocks'
import { ReaderScreen } from '@/features/ui-layout/tm/reader/ReaderScreen'

initI18n('en')

/** What a page is as tall as, by what it shows; images are measured when they decode. */
export const heights: { waiting: number; text: number; image: (page: number) => number; pdf: number } = {
  waiting: 640, text: 700, image: () => 1000, pdf: 950,
}
export const reported: string[] = []
export const saved: string[] = []

const VIEW = 800
const SCROLLERS = '[data-reader-scroll], [data-reader-pdf-surface]'
const ROWS = '[data-reader-page-id], [data-reader-unit]'
const observers = new Set<FakeIntersectionObserver>()
const resizers = new Set<(entries: []) => void>()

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
export function setScrollTop(scroller: Element, value: number) {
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
export async function settle() {
  for (let turn = 0; turn < 6; turn += 1) {
    await act(async () => {
      await new Promise(resolve => requestAnimationFrame(resolve))
      for (const resized of [...resizers]) resized([])
      for (const observer of [...observers]) observer.look()
      await new Promise(resolve => setTimeout(resolve, 15))
    })
  }
}

export async function open({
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

export const scroller = () => document.querySelector<HTMLElement>('[data-reader-scroll]')!
export const surface = () => document.querySelector<HTMLElement>('[data-reader-pdf-surface]')!
export const shownPage = () => (screen.getByLabelText('Page number') as HTMLInputElement).value
/** The page under the top edge of the column on screen, and how far into it that edge is. */
export function reading(column = scroller()) {
  const row = rowsOf(column).find(item => item.getBoundingClientRect().bottom > 1)!
  const { top, height } = row.getBoundingClientRect()
  return { page: row.dataset.readerPageId ?? row.dataset.readerUnit, into: -top / height }
}
export async function press(name: RegExp) {
  fireEvent.click(screen.getByRole('button', { name }))
  await settle()
}
export const toggleMode = () => press(/^Current: (reflowed|original)/)
export const toggleLayout = () => press(/^Current: (scrolling|one page)/)
/** As a learner does it: the wheel first, then the column moves. */
export async function wheel(column: HTMLElement, by: number) {
  fireEvent.wheel(column)
  setScrollTop(column, scrollTopOf(column) + by)
  await settle()
}
export function expectNothingWritten() {
  expect(reported).toEqual([])
  expect(saved).toEqual([])
}

beforeEach(() => {
  heights.waiting = 640
  heights.text = 700
  heights.image = () => 1000
  heights.pdf = 950
  pdf.opens = Promise.resolve()
  pdf.paints = Promise.resolve()
  reported.length = 0
  saved.length = 0
  vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
  vi.stubGlobal('ResizeObserver', class {
    constructor(private readonly callback: (entries: []) => void) {}
    observe() { resizers.add(this.callback) }
    disconnect() { resizers.delete(this.callback) }
  })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: HTMLElement
  ) {
    return boxOf(this)
  })
  Object.defineProperties(HTMLElement.prototype, {
    scrollTop: {
      configurable: true,
      get() { return this.matches(SCROLLERS) ? scrollTopOf(this) : 0 },
      set(value: number) { if (this.matches(SCROLLERS)) setScrollTop(this, value) },
    },
    scrollHeight: {
      configurable: true,
      get() { return this.matches(SCROLLERS) ? contentHeight(this) : 0 },
    },
    clientHeight: {
      configurable: true,
      get() { return this.matches(SCROLLERS) ? VIEW : 0 },
    },
    scrollTo: {
      configurable: true,
      value(options: ScrollToOptions) { if (this.matches(SCROLLERS)) setScrollTop(this, options.top ?? 0) },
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
