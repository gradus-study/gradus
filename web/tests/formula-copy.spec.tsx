// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import katex from 'katex'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import RichMarkdownRenderer from '@/components/common/RichMarkdownRenderer'
import { PresentationRenderer } from '@/components/common/presentation/PresentationRenderer'
import { initI18n } from '@/i18n/init'
import {
  FORMULA_FADE_OUT_MS,
  FORMULA_FEEDBACK_MS,
  FORMULA_HINT_ID,
} from '@/components/common/FormulaCopy'
import { formulaCopyText, formulaLineRects, formulaSource } from '@/lib/formula-copy'
import { processMarkdownContent } from '@/core/answer/latex'

vi.mock('next/dynamic', () => ({
  default: () =>
    function CodeBlock({ raw }: { raw: string }) {
      return <pre>{raw}</pre>
    },
}))

initI18n('en')

describe('formulaCopyText', () => {
  it.each([
    ['$x^2$', 'x^2'],
    ['$$\\int_0^1 f$$', '\\int_0^1 f'],
    ['\\[ a+b \\]', 'a+b'],
    ['\\(a\\)', 'a'],
    ['  E = mc^2  ', 'E = mc^2'],
  ])('strips math delimiters from %j', (input, expected) => {
    expect(formulaCopyText(input)).toBe(expected)
  })

  it('keeps an escaped dollar that only looks like a closing delimiter', () => {
    expect(formulaCopyText('$5 + \\$')).toBe('$5 + \\$')
  })

  it.each([
    ['E = mc^2 \\tag{1}', 'E = mc^2'],
    ['E = mc^2\\tag*{(A)}', 'E = mc^2'],
    ['a \\tag {2.1} + b', 'a + b'],
    ['f(x) \\tag{\\text{eq}_{1}}', 'f(x)'],
    ['$$x = 1 \\tag{3}$$', 'x = 1'],
    [
      '\\begin{aligned} a &= b \\tag{1} \\\\ c &= d \\end{aligned}',
      '\\begin{aligned} a &= b \\\\ c &= d \\end{aligned}',
    ],
  ])('drops the equation number from %j', (input, expected) => {
    expect(formulaCopyText(input)).toBe(expected)
  })

  it('does not mistake a line break followed by letters for \\tag', () => {
    expect(formulaCopyText('a \\\\tag b')).toBe('a \\\\tag b')
  })

  it('drops an inline equation number that normalisation turned into text', () => {
    const normalised = processMarkdownContent('$AX=\\lambda X \\tag{7-10}$')
    const inline = /\$([^$]+)\$/.exec(normalised)?.[1] ?? ''
    expect(inline).toContain('\\quad\\text{(7-10)}')
    expect(formulaCopyText(inline)).toBe('AX=\\lambda X')
  })

  it('keeps a trailing \\quad\\text that is not a parenthesised number', () => {
    expect(formulaCopyText('x > 0 \\quad\\text{for all } x')).toBe('x > 0 \\quad\\text{for all } x')
  })
})

describe('formulaSource', () => {
  it("reads KaTeX's TeX annotation and drops the number", () => {
    const host = document.createElement('div')
    host.innerHTML = katex.renderToString('a < b \\tag{4}', { displayMode: true })
    const root = host.querySelector('.katex-display')
    expect(root).not.toBeNull()
    expect(formulaSource(root!)).toBe('a < b')
  })
})

describe('formulaLineRects', () => {
  function stub(element: Element, left: number, top: number, right: number, bottom: number) {
    element.getBoundingClientRect = () =>
      ({
        left,
        top,
        right,
        bottom,
        width: right - left,
        height: bottom - top,
        x: left,
        y: top,
      }) as DOMRect
  }

  it('unions the bases on each line, so a formula wrapped over two lines gets two boxes', () => {
    const host = document.createElement('div')
    host.innerHTML = katex.renderToString('a + b = c + d', { displayMode: false })
    const formula = host.querySelector('.katex')!
    const bases = formula.querySelectorAll(':scope > .katex-html > .base')
    expect(bases.length).toBeGreaterThanOrEqual(2)
    bases.forEach((base, index) =>
      index === bases.length - 1
        ? stub(base, 0, 130, 40, 150)
        : stub(base, 200 + index * 20, 100, 220 + index * 20, 118)
    )
    const lines = formulaLineRects(formula)
    expect(lines).toHaveLength(2)
    expect(lines[0]).toEqual({
      left: 200,
      top: 100,
      right: 220 + (bases.length - 2) * 20,
      bottom: 118,
    })
    expect(lines[1]).toEqual({ left: 0, top: 130, right: 40, bottom: 150 })
  })
})

describe('copying formulas from rendered answers', () => {
  const writeText = vi.fn<(text: string) => Promise<void>>()

  beforeEach(() => {
    writeText.mockReset()
    writeText.mockResolvedValue(undefined)
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
  })

  afterEach(() => {
    window.getSelection()?.removeAllRanges()
  })

  /** A plain left click, optionally with the pointer moving between press and release. */
  function click(element: Element, init: MouseEventInit = {}, travel = 0) {
    const x = init.clientX ?? 20
    const y = init.clientY ?? 20
    fireEvent.pointerDown(element, { button: 0, clientX: x, clientY: y })
    fireEvent.click(element, { button: 0, ...init, clientX: x + travel, clientY: y })
  }

  it('copies an inline formula on a plain click, highlighted while the label shows', async () => {
    const { container } = render(
      <PresentationRenderer content={'Let $x^2 + y^2$ and $z$ be given.'} scope="turn-b" />
    )
    const formula = container.querySelectorAll('.katex')[0]
    expect(formula).toHaveAttribute('aria-describedby', FORMULA_HINT_ID)
    expect(document.getElementById(FORMULA_HINT_ID)).toHaveTextContent('Click to copy LaTeX')
    click(formula.querySelector('.katex-html')!)
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('x^2 + y^2'))
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Copied LaTeX')
    expect(formula).toHaveAttribute('data-formula-selected')
    expect(container.querySelectorAll('[data-formula-selected]')).toHaveLength(1)
  })

  it('draws the copied highlight around a tall inline matrix, not just its line box', async () => {
    const { container } = render(
      <PresentationRenderer
        content={'Let $B = \\begin{bmatrix}1&0\\\\0&4\\end{bmatrix}$ be given.'}
        scope="turn-m"
      />
    )
    const formula = container.querySelector('.katex') as HTMLElement
    expect(formula.querySelector('.mtable')).not.toBeNull()
    const box = (left: number, top: number, right: number, bottom: number) => () =>
      ({
        left,
        top,
        right,
        bottom,
        width: right - left,
        height: bottom - top,
        x: left,
        y: top,
      }) as DOMRect
    // The inline box is the line box; the matrix base reaches far above and below it.
    formula.getBoundingClientRect = box(50, 100, 150, 120)
    const bases = formula.querySelectorAll<HTMLElement>(':scope > .katex-html > .base')
    bases.forEach((base, index) => {
      base.getBoundingClientRect =
        index === bases.length - 1
          ? box(90, 82, 150, 138)
          : box(50 + index * 10, 103, 60 + index * 10, 118)
    })

    click(formula.querySelector('.katex-html')!)
    await waitFor(() => expect(writeText).toHaveBeenCalled())
    expect(writeText.mock.calls[0][0]).toContain('\\begin{bmatrix}')
    const highlight = await waitFor(() => {
      const element = document.querySelector<HTMLElement>('[data-formula-highlight]')
      expect(element).not.toBeNull()
      return element!
    })
    expect(document.querySelectorAll('[data-formula-highlight]')).toHaveLength(1)
    const top = parseFloat(highlight.style.top)
    const left = parseFloat(highlight.style.left)
    const bottom = top + parseFloat(highlight.style.height)
    const right = left + parseFloat(highlight.style.width)
    const katexBox = formula.getBoundingClientRect()
    expect(top).toBeLessThanOrEqual(Math.min(82, katexBox.top))
    expect(bottom).toBeGreaterThanOrEqual(Math.max(138, katexBox.bottom))
    expect(left).toBeLessThanOrEqual(katexBox.left)
    expect(right).toBeGreaterThanOrEqual(katexBox.right)
    // The formula itself is not restyled, so nothing around it moves.
    expect(formula.getAttribute('style')).toBeNull()
  })

  it('shows "Copied LaTeX" just above the formula for a moment, and announces it', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const { container } = render(
        <PresentationRenderer content={'Before\n\n$$\nE = mc^2 \\tag{1}\n$$'} scope="turn-f" />
      )
      const block = container.querySelector('[data-formula-block]') as HTMLElement
      block.getBoundingClientRect = () =>
        ({
          left: 100,
          top: 300,
          right: 500,
          bottom: 340,
          width: 400,
          height: 40,
          x: 100,
          y: 300,
        }) as DOMRect
      await act(async () => {
        click(block.querySelector('.katex-html')!)
      })
      expect(writeText).toHaveBeenCalledWith('E = mc^2')
      expect(block).toHaveAttribute('data-formula-selected')

      const label = screen.getByRole('tooltip')
      expect(label).toHaveTextContent('Copied LaTeX')
      expect(label).toHaveAttribute('data-side', 'top')
      expect(parseFloat(label.style.top)).toBeLessThan(300)
      expect(
        screen.getByText('Copied LaTeX', { selector: '#formula-copy-status' })
      ).toBeInTheDocument()

      act(() => vi.advanceTimersByTime(FORMULA_FEEDBACK_MS - 100))
      expect(screen.getByRole('tooltip')).toBeInTheDocument()
      act(() => vi.advanceTimersByTime(200))
      expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
      expect(block).not.toHaveAttribute('data-formula-selected')
    } finally {
      vi.useRealTimers()
    }
  })

  it('fades the inline highlight out after the label goes, then removes it', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const { container } = render(
        <PresentationRenderer content={'Let $x^2$ be given.'} scope="turn-g" />
      )
      const formula = container.querySelector('.katex') as HTMLElement
      const rect = () =>
        ({
          left: 50,
          top: 100,
          right: 90,
          bottom: 120,
          width: 40,
          height: 20,
          x: 50,
          y: 100,
        }) as DOMRect
      formula.getBoundingClientRect = rect
      formula
        .querySelectorAll<HTMLElement>(':scope > .katex-html > .base')
        .forEach(base => (base.getBoundingClientRect = rect))
      await act(async () => {
        click(formula.querySelector('.katex-html')!)
      })
      const highlight = document.querySelector('[data-formula-highlight]')
      expect(highlight).not.toBeNull()
      expect(highlight).not.toHaveAttribute('data-leaving')

      act(() => vi.advanceTimersByTime(FORMULA_FEEDBACK_MS))
      expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
      expect(formula).not.toHaveAttribute('data-formula-selected')
      expect(document.querySelector('[data-formula-highlight]')).toHaveAttribute('data-leaving')

      act(() => vi.advanceTimersByTime(FORMULA_FADE_OUT_MS))
      expect(document.querySelector('[data-formula-highlight]')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('says so above the formula when the clipboard refuses', async () => {
    writeText.mockRejectedValue(new Error('denied'))
    const execCommand = document.execCommand
    document.execCommand = vi.fn(() => false)
    try {
      const { container } = render(<PresentationRenderer content={'Take $k$.'} scope="turn-g" />)
      click(container.querySelector('.katex')!)
      expect(await screen.findByRole('tooltip')).toHaveTextContent('Could not copy LaTeX')
    } finally {
      document.execCommand = execCommand
    }
  })

  it('does not copy after a drag, with a selection, with a modifier, or off a formula', async () => {
    const { container } = render(
      <PresentationRenderer content={'Plain words and $q$ here.'} scope="turn-d" />
    )
    const paragraph = container.querySelector('p')!
    const formula = container.querySelector('.katex')!

    click(formula, {}, 30)
    click(formula, { shiftKey: true })
    click(formula, { ctrlKey: true })
    click(formula, { metaKey: true })
    click(formula, { altKey: true })
    click(paragraph)

    const range = document.createRange()
    range.selectNodeContents(paragraph)
    window.getSelection()!.addRange(range)
    click(formula)

    await new Promise(resolve => setTimeout(resolve, 20))
    expect(writeText).not.toHaveBeenCalled()
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
  })

  it('leaves the native context menu alone', () => {
    const { container } = render(<PresentationRenderer content={'Take $k$.'} scope="turn-c" />)
    const event = new MouseEvent('contextmenu', {
      bubbles: true,
      cancelable: true,
      clientX: 5,
      clientY: 5,
    })
    container.querySelector('.katex')!.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(false)
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('follows an equation reference instead of copying the formula in its label', async () => {
    const { container } = render(
      <PresentationRenderer
        content={':eqref[Eq. $(2)$]{n=2}\n\n$$\nx=2\\tag{2}\n$$'}
        scope="turn-i"
      />
    )
    const link = container.querySelector('a.presentation-eqref')
    // Needs the real remark-directive (CI); a local stub renders no link.
    if (!link) return
    click(link.querySelector('.katex') ?? link)
    await new Promise(resolve => setTimeout(resolve, 20))
    expect(writeText).not.toHaveBeenCalled()
    expect(container.querySelector('.presentation-equation')).toHaveClass('citation-entry-emphasis')
  })

  it('copies a focused display formula with Enter or Space; inline formulas are not tab stops', async () => {
    const { container } = render(
      <PresentationRenderer content={'Inline $a$ here.\n\n$$\nb = c\n$$'} scope="turn-h" />
    )
    const block = container.querySelector('[data-formula-block]') as HTMLElement
    expect(block.tabIndex).toBe(0)
    expect(block).toHaveAttribute('aria-describedby', FORMULA_HINT_ID)
    expect(container.querySelector('p .katex')!.closest('[tabindex]')).toBeNull()

    block.focus()
    expect(fireEvent.keyDown(block, { key: 'Enter' })).toBe(false)
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1))
    expect(writeText).toHaveBeenLastCalledWith('b = c')
    expect(fireEvent.keyDown(block, { key: ' ' })).toBe(false)
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2))
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Copied LaTeX')
  })

  it('follows a link whose text is a formula instead of copying it', async () => {
    const { container } = render(
      <RichMarkdownRenderer
        content={'See [$x^2$](https://example.com/x).'}
        variant="prose"
        enableMath
      />
    )
    await waitFor(() => expect(container.querySelector('a .katex')).not.toBeNull())
    click(container.querySelector('a .katex-html')!)
    await new Promise(resolve => setTimeout(resolve, 20))
    expect(writeText).not.toHaveBeenCalled()
  })

  it('copies display and inline formulas in the chat Markdown renderer', async () => {
    const { container } = render(
      <RichMarkdownRenderer
        content={'Inline $a+b$ text.\n\n$$\n\\frac{1}{2} \\tag{2}\n$$'}
        variant="prose"
        enableMath
      />
    )
    await waitFor(() =>
      expect(container.querySelector('[data-formula-block] .katex-display')).not.toBeNull()
    )
    expect(container.querySelector('button')).toBeNull()
    const block = container.querySelector('[data-formula-block]')!
    click(block.querySelector('.katex-html')!)
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith('\\frac{1}{2}'))
    expect(block).toHaveAttribute('data-formula-selected')

    const inline = container.querySelector('p .katex')!
    click(inline)
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith('a+b'))
    expect(inline).toHaveAttribute('data-formula-selected')
    expect(block).not.toHaveAttribute('data-formula-selected')
  })
})
