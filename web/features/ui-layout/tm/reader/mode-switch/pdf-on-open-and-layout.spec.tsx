// MIT-licensed project file (not derived from DeepTutor sources).
// Reading position when a PDF opens or the layout changes.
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
  scroller,
  settle,
  shownPage,
  surface,
  toggleLayout,
  wheel,
} from '@/tests/helpers/reader-mode-switch'

// The file is fetched part by part before pdf.js sees it; `page-view/file-range-retries.spec.tsx` covers that.
vi.mock('@/page-view/pdf-file', async () => (await import('@/tests/helpers/reader-mode-switch-mocks')).pdfFileModule())

vi.mock('@/page-view/pdfjs', async () => (await import('@/tests/helpers/reader-mode-switch-mocks')).pdfjsModule())

const PDF_BOOK = { page: 20, pdfUrl: '/book.pdf' }

describe('switching the view of a PDF book', () => {
  it('follows the page images of the next book after a PDF took over', async () => {
    const show = await open({ ...PDF_BOOK, mode: 'original' })
    expect(scroller()).toBeNull()

    let arrive = () => {}
    pdf.opens = new Promise(resolve => (arrive = resolve))
    await show('next', 5)
    expect(shownPage()).toBe('5')
    await wheel(scroller(), 3000)
    const page = shownPage()
    expect(Number(page)).toBeGreaterThan(6)
    await act(async () => arrive())
    await settle()
    expect(scroller()).toBeNull()
    expect(reading(surface()).page).toBe(page)
    expect(shownPage()).toBe(page)
  })
})

describe('a PDF that is on screen from the start', () => {
  it('follows the learner', async () => {
    await open({ page: 5, pdfUrl: '/sent.pdf', file: true })
    expect(shownPage()).toBe('5')
    await wheel(surface(), heights.pdf * 3)
    expect(shownPage()).toBe('8')
    expect(reported.at(-1)).toBe('8')
  })
})

describe('switching between scrolling and one page at a time', () => {
  it.each(['reflow', 'original'] as const)('undoes it on the page being read (%s)', async mode => {
    await open({ page: 20, mode, layout: 'paged' })
    await toggleLayout()
    expect(shownPage()).toBe('20')
    expect(reading().page).toBe('20')
    expectNothingWritten()
    await wheel(scroller(), 2500)
    const page = shownPage()
    expect(Number(page)).toBeGreaterThan(21)
    await press(/^Undo$/)
    expect(shownPage()).toBe(page)
    await toggleLayout()
    expect(shownPage()).toBe(page)
    expect(reading().page).toBe(page)
  })
})
