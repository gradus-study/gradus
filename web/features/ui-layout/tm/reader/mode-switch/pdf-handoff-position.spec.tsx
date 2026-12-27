// MIT-licensed project file (not derived from DeepTutor sources).
// Reading position around PDF scroll and page boundaries.
import { fireEvent } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { ReaderCatalogToc } from '@/lib/reader'
import { pdf, PAGES } from '@/tests/helpers/reader-mode-switch-mocks'
import {
  expectNothingWritten,
  heights,
  open,
  press,
  reading,
  reported,
  saved,
  scroller,
  settle,
  setScrollTop,
  shownPage,
  surface,
  toggleMode,
  wheel,
} from '@/tests/helpers/reader-mode-switch'

// The file is fetched part by part before pdf.js sees it; `page-view/file-range-retries.spec.tsx` covers that.
vi.mock('@/page-view/pdf-file', async () => (await import('@/tests/helpers/reader-mode-switch-mocks')).pdfFileModule())

vi.mock('@/page-view/pdfjs', async () => (await import('@/tests/helpers/reader-mode-switch-mocks')).pdfjsModule())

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
