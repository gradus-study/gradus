// MIT-licensed project file (not derived from DeepTutor sources).

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { createRef } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { initI18n } from '@/i18n/init'
import { rememberPageGeometry } from '@/lib/reader'
import type { ReaderPage } from '@/core/reading/types'
import { ReaderPageView } from './ReaderPageView'

initI18n('en')

const PAGE: ReaderPage = {
  id: '1', bookId: 'synthetic', title: '', chapterId: '', chapterTitle: '', index: 0,
  quality: 'ok', imageUrl: '/synthetic.png',
  blocks: [
    { id: 'p0-b0', html: '<p>Area <span class="tm-reader-math">x^2</span>.</p><p><span class="tm-reader-math tm-reader-math-display">x &lt; y</span></p><pre><code>$literal$</code></pre>' },
    { id: 'p0-b1', html: '<p>From $5 to $10.</p>' },
  ],
}

function view(page: ReaderPage) {
  return <ReaderPageView
    pageRef={page} entry={{ status: 'ready', page }} mode="reflow"
    pageNumber={1} pageCount={1} lazy={false} rootRef={createRef<HTMLElement>()}
    onNear={() => {}} onOpenImage={() => {}}
  />
}

describe('reflow presentation', () => {
  it('renders inline and display formulas while keeping code literal and block anchors stable', async () => {
    const { container, rerender } = render(view(PAGE))
    await waitFor(() => expect(container.querySelectorAll('.katex')).toHaveLength(2))
    expect(container.querySelector('.katex-display')).not.toBeNull()
    expect(container.querySelector('code')?.textContent).toBe('$literal$')
    expect(screen.getByText('From $5 to $10.')).toBeInTheDocument()
    expect(container.querySelector('[data-reader-block-id="p0-b0"]')).not.toBeNull()
    rerender(view(PAGE))
    await waitFor(() => expect(container.querySelectorAll('.katex')).toHaveLength(2))
  })

  it('reads dollar delimiters only inside tables and captions', async () => {
    const html =
      '<p>plain $a$</p><figure><figcaption class="tm-reader-dollar-math">Table $b$</figcaption>' +
      '<div class="tm-reader-dollar-math"><table><tr><td>$c$</td></tr></table></div></figure>'
    const { container } = render(view({ ...PAGE, blocks: [{ id: 'p0-b0', html }] }))
    await waitFor(() => expect(container.querySelectorAll('.katex')).toHaveLength(2))
    expect(container.querySelector('td .katex')).not.toBeNull()
    expect(screen.getByText('plain $a$')).toBeInTheDocument()
  })

  it.each(['low', 'missing'] as const)('uses the page image for %s quality', (quality) => {
    const { container } = render(view({ ...PAGE, quality }))
    expect(screen.getByRole('img').getAttribute('src')).toBe('/synthetic.png')
    expect(container.querySelector('[data-reader-reflow]')).toBeNull()
  })
})

describe('copying a formula', () => {
  const writeText = vi.fn(async (_text: string) => undefined)

  async function formulas(page = PAGE) {
    writeText.mockClear()
    Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true })
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    const { container } = render(view(page))
    await waitFor(() => expect(container.querySelector('.katex-display')).not.toBeNull())
    return container
  }

  it('copies the LaTeX of the inline or display formula that is clicked', async () => {
    const container = await formulas()
    fireEvent.click(container.querySelector('p > .tm-reader-math:not(.tm-reader-math-display) .katex-html')!)
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith('x^2'))
    fireEvent.click(container.querySelector('.katex-display .katex-html')!)
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith('x < y'))
    expect((await screen.findAllByText('Copied LaTeX')).length).toBeGreaterThan(0)
  })

  it('copies a display formula from the keyboard, also in a table', async () => {
    const container = await formulas({ ...PAGE, blocks: [{ id: 'p0-b0', html:
      '<div class="tm-reader-dollar-math"><table><tr><td>$$a+b$$</td></tr></table></div>' }] })
    const block = container.querySelector<HTMLElement>('[data-formula-block]')!
    expect(block.tabIndex).toBe(0)
    fireEvent.keyDown(block, { key: 'Enter' })
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith('a+b'))
  })

  it('copies nothing when the surrounding text is clicked', async () => {
    const container = await formulas()
    fireEvent.click(container.querySelector('p')!)
    fireEvent.click(container.querySelector('code')!)
    await Promise.resolve()
    expect(writeText).not.toHaveBeenCalled()
  })
})

describe('a book of many pages', () => {
  it('leaves the other page slots alone when one page changes', () => {
    const rendered = new Set<string>()
    const rootRef = createRef<HTMLElement>()
    const ignore = () => {}
    const slots = ['1', '2'].map((id, index) => ({
      pageRef: { ...PAGE, id, index },
      // Every render of a slot reads its entry's status.
      entry: {
        get status() {
          rendered.add(id)
          return 'loading' as const
        },
      },
    }))
    const column = () => slots.map(({ pageRef, entry }) => (
      <ReaderPageView
        key={pageRef.id} bookId="many" pageRef={pageRef} entry={entry} mode="reflow"
        pageNumber={pageRef.index + 1} pageCount={2} lazy={false} rootRef={rootRef}
        onNear={ignore} onOpenImage={ignore}
      />
    ))
    const { rerender } = render(<>{column()}</>)
    // The first decoded page sets the shape every waiting page reserves.
    act(() => void rememberPageGeometry('many', '1', 800, 1000))
    expect([...rendered]).toEqual(['1', '2'])
    rendered.clear()

    // The current page changed: the column renders again, its pages do not.
    rerender(<>{column()}</>)
    expect([...rendered]).toEqual([])
    act(() => void rememberPageGeometry('many', '2', 800, 1200))
    expect([...rendered]).toEqual(['2'])
  })
})
