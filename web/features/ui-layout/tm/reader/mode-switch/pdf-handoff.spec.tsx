// MIT-licensed project file (not derived from DeepTutor sources).
// Reading position while a PDF loads and takes over.
import { act } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { pdf } from '@/tests/helpers/reader-mode-switch-mocks'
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
  it('keeps the page while the PDF is on its way and when it takes over', async () => {
    let arrive = () => {}
    pdf.opens = new Promise(resolve => (arrive = resolve))
    await open(PDF_BOOK)
    // Near the end of the page, the next one covers most of the view.
    await wheel(scroller(), heights.text * 0.8)
    expect(shownPage()).toBe('20')
    reported.length = saved.length = 0

    await toggleMode()
    expect(scroller()).not.toBeNull()
    expect(reading().page).toBe('20')
    await act(async () => arrive())
    await settle()
    expect(scroller()).toBeNull()
    expect(reading(surface()).page).toBe('20')
    expect(shownPage()).toBe('20')
    expectNothingWritten()

    await toggleMode()
    expect(reading().page).toBe('20')
    expect(reading().into).toBeCloseTo(0.8, 1)
    expect(shownPage()).toBe('20')
    expectNothingWritten()
  })

  it.each(['opens', 'paints'] as const)('goes back to the text before the PDF %s', async step => {
    pdf[step] = new Promise(() => {})
    await open(PDF_BOOK)
    await wheel(scroller(), heights.text * 0.3)
    await toggleMode()
    expect(scroller()).not.toBeNull()
    await toggleMode()
    expect(shownPage()).toBe('20')
    expect(reading().page).toBe('20')
    expect(reading().into).toBeCloseTo(0.3, 1)
    expectNothingWritten()
  })

  it.each(['scroll', 'paged'] as const)(
    'follows the learner in the PDF, and undoes the switch there (%s)',
    async layout => {
      await open({ ...PDF_BOOK, layout })
      await toggleMode()
      expect(scroller()).toBeNull()
      expect(shownPage()).toBe('20')
      expectNothingWritten()

      await wheel(surface(), heights.pdf * 3)
      expect(shownPage()).toBe('23')
      expect(reported.at(-1)).toBe('23')
      await press(/^Undo$/)
      expect(shownPage()).toBe('23')
      expect(reading().page).toBe('23')
    }
  )

  it('counts a small move after the handoff', async () => {
    await open(PDF_BOOK)
    await wheel(scroller(), heights.text * 0.8)
    await toggleMode()
    expect(shownPage()).toBe('20')
    await wheel(surface(), 10)
    expect(shownPage()).toBe('21')
  })
})
