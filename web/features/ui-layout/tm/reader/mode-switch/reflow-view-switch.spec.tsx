// MIT-licensed project file (not derived from DeepTutor sources).
// Reading position when switching between reflow and original pages.
import { fireEvent, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { PAGES } from '@/tests/helpers/reader-mode-switch-mocks'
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
  toggleMode,
  wheel,
} from '@/tests/helpers/reader-mode-switch'

// The file is fetched part by part before pdf.js sees it; `page-view/file-range-retries.spec.tsx` covers that.
vi.mock('@/page-view/pdf-file', async () => (await import('@/tests/helpers/reader-mode-switch-mocks')).pdfFileModule())

vi.mock('@/page-view/pdfjs', async () => (await import('@/tests/helpers/reader-mode-switch-mocks')).pdfjsModule())

describe('switching between the reflowed and the original view', () => {
  it.each([
    ['reflow', false],
    ['reflow', true],
    ['original', false],
    ['original', true],
  ] as const)('keeps the page when leaving %s (side panel: %s)', async (mode, compact) => {
    await open({ page: 20, mode, compact })
    await wheel(scroller(), heights.text * 0.4)
    const before = reading()
    expect(before.page).toBe('20')

    await toggleMode()
    expect(shownPage()).toBe('20')
    expect(reading().page).toBe('20')
    expect(reading().into).toBeCloseTo(before.into, 1)
    expectNothingWritten()

    // The pages before it turn out to have another shape than was reserved.
    heights.image = page => (page < 20 ? 1300 : 1100)
    heights.text = 820
    await settle()
    expect(shownPage()).toBe('20')
    expect(reading().page).toBe('20')
    expectNothingWritten()

    await toggleMode()
    expect(shownPage()).toBe('20')
    expect(reading().page).toBe('20')
    expectNothingWritten()

    // From here on the learner's own scrolling counts again.
    await wheel(scroller(), 1500)
    expect(Number(shownPage())).toBeGreaterThan(20)
    expect(reported.at(-1)).toBe(shownPage())
  })

  it.each(['reflow', 'original'] as const)(
    'keeps the last page, which cannot reach the top edge, when leaving %s',
    async mode => {
      heights.image = page => (page === PAGES ? 300 : 1000)
      await open({ page: PAGES, mode })
      heights.text = 300
      await settle()
      expect(shownPage()).toBe(String(PAGES))
      await toggleMode()
      await toggleMode()
      expect(shownPage()).toBe(String(PAGES))
      expectNothingWritten()
    }
  )

  it('keeps the page when it is shown alone', async () => {
    await open({ page: 20, layout: 'paged' })
    await toggleMode()
    expect(shownPage()).toBe('20')
    await toggleMode()
    expect(shownPage()).toBe('20')
    expect(reading().page).toBe('20')
    expectNothingWritten()
  })

  it('undoes the switch without leaving the page', async () => {
    await open({ page: 20 })
    await toggleMode()
    await press(/^Undo$/)
    expect(shownPage()).toBe('20')
    expect(reading().page).toBe('20')
    expectNothingWritten()
  })

  it('undoes the switch on the page the learner went on to', async () => {
    await open({ page: 20 })
    await toggleMode()
    await wheel(scroller(), 3000)
    const page = shownPage()
    expect(Number(page)).toBeGreaterThan(21)
    await press(/^Undo$/)
    expect(shownPage()).toBe(page)
    expect(reading().page).toBe(page)
  })

  it('keeps the page when the learner is still scrolling as the view changes', async () => {
    await open({ page: 20 })
    await wheel(scroller(), heights.text * 0.4)
    // The wheel turns before the frame in which the new column is measured.
    fireEvent.click(screen.getByRole('button', { name: /^Current: reflowed/ }))
    fireEvent.wheel(scroller())
    await settle()
    expect(shownPage()).toBe('20')
    expect(reading().page).toBe('20')
    expect(reading().into).toBeCloseTo(0.4, 1)
    expectNothingWritten()
  })
})
