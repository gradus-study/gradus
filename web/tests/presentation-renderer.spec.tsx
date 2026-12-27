// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import {
  PresentationRenderer,
  type PresentationRendererProps,
} from '@/components/common/presentation/PresentationRenderer'
import { PRESENTATION_DEMO } from '@/lib/presentation/demo'
import { presentationId } from '@/core/answer/presentation/types'
import { initI18n } from '@/i18n/init'
import {
  ESCAPED_BRACKET_CASES,
  INLINE_CODE_DIRECTIVE_CASE,
  TABLE_PIPE_CASES,
} from './presentation-review-cases'

// Test the existing highlighter boundary without pulling app-shell preferences into this unit.
// The actual Markdown/directive/math parsers remain unmocked.
vi.mock('next/dynamic', () => ({
  default: () =>
    function CodeBlock({ raw, lang }: { raw: string; lang: string }) {
      return (
        <pre data-language={lang}>
          <code>{raw}</code>
        </pre>
      )
    },
}))

initI18n('en')

function view(content: string, props: Partial<PresentationRendererProps> = {}) {
  return render(<PresentationRenderer content={content} scope="turn-a" {...props} />)
}

describe('attributes Markdown gives its blocks', () => {
  it('counts on in an ordered list that starts later', () => {
    const { container } = view('1. one\n2. two\n\nA break.\n\n3. three\n4. four')
    const lists = [...container.querySelectorAll('ol')]
    expect(lists.map(list => list.start)).toEqual([1, 3])
  })

  it('aligns table columns as the table says', () => {
    const { container } = view('| a | b | c |\n| --- | ---: | :---: |\n| 1 | 2 | 3 |')
    const aligned = (tag: string) =>
      [...container.querySelectorAll<HTMLElement>(tag)].map(cell => cell.style.textAlign)
    expect(aligned('th')).toEqual(['', 'right', 'center'])
    expect(aligned('td')).toEqual(['', 'right', 'center'])
  })

  it('lets every block take its direction from its own text', () => {
    const { container } = view(
      '# مرحبا\n\n## مرحبا\n\nمرحبا\n\n- مرحبا\n\n1. مرحبا\n\n> مرحبا\n\n| مرحبا |\n| --- |\n| مرحبا |'
    )
    for (const tag of ['h3', 'h4', 'p', 'ul', 'ol', 'li', 'blockquote', 'th', 'td']) {
      expect(container.querySelector(tag), tag).toHaveAttribute('dir', 'auto')
    }
  })
})

describe('presentation directive rendering', () => {
  it('recognizes directive citations and leaves legacy structures as prose', () => {
    const { container } = view(
      '# Answer\n\n:cite[1,2,3,4]{loc="p. 5"}\n\n' +
        '[1, p. 45] [1][2]\n\n![图 1 标题](/presentation-demo.svg)\n\n' +
        '图 1 标题\n\n（资料来源：文献[1]）\n\n## 参考与引用\n\n[1] A book'
    )
    expect(container.querySelectorAll('.citation-group a')).toHaveLength(4)
    expect(screen.getByRole('heading', { name: 'Answer' }).tagName).toBe('H3')
    expect(container.querySelectorAll('a')).toHaveLength(4)
    expect(container).toHaveTextContent('[1, p. 45] [1][2]')
    expect(container).toHaveTextContent('（资料来源：文献[1]）')
    expect(
      container.querySelector('figure, figcaption, section, img, .md-figure-source')
    ).toBeNull()
  })

  it('renders repaired CJK emphasis across streamed prefixes and at completion', () => {
    const input = '用**散列（hashing）**会不会更好，……而**槽位（slot）**则是……'
    const { container, rerender } = view('', { language: 'zh', streaming: true })
    for (let index = 1; index <= input.length; index += 3) {
      rerender(
        <PresentationRenderer
          content={input.slice(0, index)}
          language="zh"
          scope="turn-a"
          streaming
        />
      )
      expect(container.querySelector('.presentation-renderer')?.textContent).not.toContain('**')
    }
    rerender(<PresentationRenderer content={input} language="zh" scope="turn-a" />)
    expect([...container.querySelectorAll('strong')].map(node => node.textContent)).toEqual([
      '散列（hashing）',
      '槽位（slot）',
    ])
    expect(container.querySelector('.presentation-renderer')?.textContent).not.toContain('**')
  })

  it.each(['word**"quoted"**word', '**Note:**text'])(
    'does not repair English emphasis boundaries: %s',
    input => {
      const { container } = view(input, { language: 'en' })
      expect(container.querySelector('.presentation-renderer')?.textContent).toBe(input)
    }
  )

  it('repairs emphasis in table cells and registered directive label lines', () => {
    const { container } = view(
      '| Term |\n|---|\n| 中文**，重点**内容 |\n\n:::table[中文**，标题**]\n| A |\n|---|\n| 1 |\n:::',
      { language: 'zh' }
    )
    expect(container.querySelector('td strong')).toHaveTextContent('，重点')
    expect(container.querySelector('.presentation-table figcaption strong')).toHaveTextContent(
      '，标题'
    )
  })

  describe('strict regressions', () => {
    it.each(['| A | B |\n|---|---|\n| $x\\ $ | 1 |', '| A | B |\n|---|---|\n| $x\\ $ | $y$ |'])(
      'renders table control spaces without fallback or merged columns: %s',
      input => {
        const { container } = view(input)
        const cells = screen.getAllByRole('cell')
        expect(cells).toHaveLength(2)
        expect(cells[0].querySelector('.katex')).toBeTruthy()
        expect(cells[0].querySelector('annotation')?.textContent).toBe('x\\ ')
        if (input.includes('$y$')) {
          expect(cells[1].querySelector('annotation')?.textContent).toBe('y')
        } else {
          expect(cells[1]).toHaveTextContent('1')
        }
        expect(container.querySelector('.katex-error')).toBeNull()
      }
    )

    it.each([
      '比例是 1:2，时间 12:30，注意:ATP 很重要。',
      'Ratio A:B',
      'Chapter 2:Introduction',
      ':future',
      ':future{id=1}',
      '::future',
      ':cite',
      '::figure{n=1 label="Figure 1" src="/synthetic.svg"}',
      ':future[Inline $x$]{id=1}',
      '::future[Leaf label]',
      ':::future[Wrapper title]\nBody **text**\n:::',
      ':::future[Ignored wrapper title]\nVisible container body with $x=2$.\n:::',
    ])('keeps ordinary colons and unknown or label-less source verbatim: %s', input => {
      const { container } = view(input)
      expect(container.querySelector('.presentation-renderer')?.textContent).toBe(input)
      expect(container.querySelector('a, img, .katex')).toBeNull()
    })

    it('renders quoted table containers with their caption', () => {
      const input = '> :::table[T]\n> | A |\n> |---|\n> | 1 |\n> :::'
      const { container } = view(input)
      expect(
        container.querySelector('blockquote .presentation-table figcaption')
      ).toHaveTextContent('T')
      expect(screen.getByRole('table')).toHaveTextContent('1')
    })

    it('keeps a four-colon outer container incomplete after an inner close', () => {
      const input = '::::table[Outer]\n:::code\n```text\nx\n```\n:::'
      const { container, rerender } = view(input, { streaming: true })
      expect(container.querySelector('.presentation-table')).toBeNull()
      expect(container).not.toHaveTextContent('Outer')
      expect(container.querySelector('code')).toHaveTextContent('x')
      rerender(<PresentationRenderer content={`${input}\n::::`} scope="turn-a" />)
      expect(container.querySelector('.presentation-table figcaption')).toHaveTextContent('Outer')
    })

    it('renders a text-mode pipe in a table formula without a KaTeX fallback', () => {
      const input = '| A | B |\n|---|---|\n| $\\text{a|b}$ | 1 |'
      const { container } = view(input)
      const cells = screen.getAllByRole('cell')
      expect(cells).toHaveLength(2)
      expect(cells[0].querySelector('.katex')).toBeTruthy()
      expect(cells[0].querySelector('annotation')).toHaveTextContent(String.raw`\text{a\textbar b}`)
      expect(cells[0].querySelector('.katex-html')).toHaveTextContent('a|b')
      expect(cells[1]).toHaveTextContent('1')
      expect(container.querySelector('.katex-error')).toBeNull()
    })

    it('renders existing display row spacing and subsequent bracket math independently', () => {
      const input = String.raw`$$
\begin{aligned}
a &= b \\[6pt]
c &= d
\end{aligned}
$$

以及 \[x=1\]`
      const { container } = view(input)
      expect(container.querySelectorAll('.katex-display')).toHaveLength(2)
      expect(container.querySelectorAll('annotation')[0]).toHaveTextContent(String.raw`\\[6pt]`)
      expect(container).not.toHaveTextContent(String.raw`\[x=1`)
    })

    it('renders escaped reference brackets as prose', () => {
      const { container } = view(String.raw`参考 \[1\] 的结论。`)
      expect(container).toHaveTextContent('参考 [1] 的结论。')
      expect(container.querySelector('.katex')).toBeNull()
    })

    it.each(ESCAPED_BRACKET_CASES)('keeps escaped prose brackets literal: %s', input => {
      for (const prefix of ['', ':cite[2]\n\n']) {
        const { container, unmount } = view(prefix + input)
        expect(container).toHaveTextContent(input.replace(/\\([\[\]])/g, '$1'))
        expect(container.querySelector('.katex')).toBeNull()
        unmount()
      }
    })

    it('renders formulas after incomplete directive syntax inside code', () => {
      for (const prefix of ['', ':cite[2]\n\n']) {
        const { container, unmount } = view(prefix + INLINE_CODE_DIRECTIVE_CASE)
        expect(container.querySelector('code')).toHaveTextContent(':cite[1')
        expect([...container.querySelectorAll('annotation')].map(node => node.textContent)).toEqual(
          ['x+y', 'a,b']
        )
        unmount()
      }
    })

    it.each([
      ['> :::future[Title]\n> Body\n> :::', ':::future[Title]\nBody\n:::'],
      ['> > :::future[Title]\n> > Body\n> > :::', ':::future[Title]\nBody\n:::'],
      ['> :::future[Title]\n> > Body\n> :::', ':::future[Title]\n> Body\n:::'],
    ])('removes only enclosing quote prefixes from unknown source: %s', (input, literal) => {
      const { container } = view(input)
      expect(container.querySelector('blockquote .whitespace-pre-wrap')?.textContent).toBe(literal)
    })

    it('renders math after a completed citation and half-open interval', () => {
      const input = String.raw`结果:cite[1] 在半开区间 $[0, 1)$ 上满足 \(x + y\) 且 $a，b$。`
      const { container } = view(input)
      expect([...container.querySelectorAll('annotation')].map(node => node.textContent)).toEqual([
        '[0, 1)',
        'x + y',
        'a,b',
      ])
      expect(container).not.toHaveTextContent(String.raw`\(x + y\)`)
    })
  })

  it.each(TABLE_PIPE_CASES)('renders exactly one complete strict table formula: %s', input => {
    for (const prefix of ['', ':cite[2]\n\n']) {
      const { container, unmount } = view(prefix + input)
      const cells = container.querySelectorAll('td')
      expect(cells).toHaveLength(2)
      expect(cells[0].querySelectorAll('.katex')).toHaveLength(1)
      expect(cells[0].querySelector('annotation')?.textContent?.trim()).toMatch(/\S/)
      expect(cells[0].querySelector('.katex-html')).toHaveTextContent('∣x∣')
      expect(cells[0].textContent).not.toContain('$')
      expect(cells[1]).toHaveTextContent('1')
      expect(container.querySelector('.katex-error')).toBeNull()
      unmount()
    }
  })

  it('renders unlimited citation IDs and literal locators, including modified clicks', () => {
    const click = vi.fn(() => true)
    view(':cite[1,2,3,4]{loc="p. 3"}', {
      citationLinkFor: id => ({ href: `https://example.invalid/${id}`, external: true }),
      onCitationClick: click,
    })
    expect(screen.getAllByRole('link')).toHaveLength(4)
    expect(screen.getByText(/p\. 3/)).toBeVisible()
    fireEvent.click(screen.getByRole('link', { name: '4' }))
    expect(click).toHaveBeenCalledWith(['4'], '')
    click.mockClear()
    fireEvent.click(screen.getByRole('link', { name: '4' }), { ctrlKey: true })
    expect(click).not.toHaveBeenCalled()
    expect(screen.getByRole('link', { name: '4' })).toHaveAttribute('target', '_blank')
  })

  it('renders references and the unnumbered exercise bank without inventing a number', () => {
    const { container } = view(
      ':::references[References]\n::ref[Synthetic source]{n=3}\n::ref[Synthetic bank]{kind=exercise_bank}\n:::'
    )
    expect(screen.getByRole('heading', { name: 'References' })).toBeVisible()
    const entry = document.getElementById(presentationId('turn-a', 'ref', '3'))!
    expect(entry).toHaveTextContent('[3]Synthetic source')
    expect(entry.querySelector('a')).toBeNull()
    expect(screen.getByText('Synthetic bank')).toBeVisible()
    expect(container.querySelectorAll('[id]')).toHaveLength(1)
  })

  it('renders reference entries as text with emphasis and a trailing source control', () => {
    const click = vi.fn(() => true)
    const { container } = view(
      ':::references[References]\n' +
        '::ref[S. H. Friedberg, \\*Linear algebra\\*, 4th ed. \\[M\\]]{n=1}\n' +
        '::ref[Web page]{n=2}\n::ref[No target]{n=3}\n:::',
      {
        citationLinkFor: id =>
          id === '1'
            ? { href: '/reader/book-1?page=77', page: '77' }
            : id === '2'
              ? { href: 'https://example.invalid/two', external: true }
              : null,
        onCitationClick: click,
      }
    )
    const first = document.getElementById(presentationId('turn-a', 'ref', '1'))!
    expect(first).toHaveTextContent('S. H. Friedberg, Linear algebra, 4th ed. [M]')
    expect(first).not.toHaveTextContent('*')
    expect(first.querySelector('em')).toHaveTextContent('Linear algebra')
    const links = [...container.querySelectorAll('.presentation-references a')]
    expect(links).toHaveLength(2)
    expect(links.map(link => link.textContent)).toEqual(['', ''])
    const reader = screen.getByRole('link', { name: 'Open page 77 in reader' })
    expect(reader).toHaveAttribute('href', '/reader/book-1?page=77')
    fireEvent.click(reader)
    expect(click).toHaveBeenCalledWith(['1'], '')
    expect(screen.getByRole('link', { name: 'Open in browser' })).toHaveAttribute(
      'target',
      '_blank'
    )
    expect(
      document.getElementById(presentationId('turn-a', 'ref', '3'))!.querySelector('a')
    ).toBeNull()
  })

  it('lands a citation without a source on its reference entry and marks it', () => {
    view(':cite[3]\n\n:::references[References]\n::ref[Synthetic source]{n=3}\n:::')
    fireEvent.click(screen.getByRole('link', { name: '3' }))
    expect(document.getElementById(presentationId('turn-a', 'ref', '3'))).toHaveClass(
      'citation-entry-emphasis'
    )
  })

  it('renders emphasis in figure captions and table titles, upright for Han text', () => {
    const { container } = view(
      '::figure[A \\*plot\\*]{n=1 label="Figure 1" src="/presentation-demo.svg"}\n\n' +
        ':::table[\\*计数\\*]{label="表 1"}\n| A |\n|---|\n| 1 |\n:::'
    )
    expect(container.querySelector('figure em')).toHaveTextContent('plot')
    expect(container.querySelector('img')).toHaveAttribute('alt', 'A plot')
    expect(container.querySelector('.presentation-table em')).toBeNull()
    expect(container.querySelector('.presentation-table figcaption')).toHaveTextContent('表 1 计数')
    expect(container).not.toHaveTextContent('*')
  })

  it('renders figure labels and notes as supplied, with math and the shared image component', () => {
    const { container } = view(
      '::figure[Count $x$]{n=7 label="Figure 7" src="/presentation-demo.svg" source=3 note="Synthetic source"}'
    )
    const figure = container.querySelector('figure')!
    expect(figure.querySelector('img')).toHaveAttribute('src', '/presentation-demo.svg')
    expect(figure.lastElementChild?.tagName).toBe('FIGCAPTION')
    expect(figure.querySelector('.katex')).toBeTruthy()
    expect(figure.querySelector('.md-figure-title')).toHaveTextContent('Figure 7 Count')
    expect(figure.querySelector('.md-figure-source')).toHaveTextContent('Synthetic source')
    expect(figure.querySelector('.md-figure-source a')).toBeNull()
  })

  it('puts the table title above and its note below a GFM table', () => {
    const { container } = view(
      ':::table[Counts]{label="Table 2" note="Synthetic note"}\n| A | B |\n|---|---|\n| $x$ | 2 |\n:::'
    )
    const figure = container.querySelector('.presentation-table')!
    expect(figure.firstElementChild?.tagName).toBe('FIGCAPTION')
    expect(screen.getByRole('table')).toHaveTextContent('A')
    expect(figure.lastElementChild).toHaveTextContent('Synthetic note')
    expect(figure.querySelector('.katex')).toBeTruthy()
  })

  it('allows absent table/code metadata and delegates code languages', () => {
    const { container } = view(
      ':::table\n| A |\n|---|\n| 1 |\n:::\n\n:::code\n```python\nx = 1\n```\n:::\n\n```pseudocode\nCOUNT x\n```\n\n```text\n1\n```'
    )
    expect(container.querySelector('figcaption')).toBeNull()
    expect(container.querySelectorAll('[data-language="python"]')).toHaveLength(1)
    expect(container.querySelectorAll('[data-language="text"]')).toHaveLength(2)
  })

  it('renders titled code with literal directives and formula delimiters inside', () => {
    const { container } = view(
      ':::code[Program]{n=1 label="Code 1" note="Synthetic note"}\n```text\n:cite[3] $x$ \\(y\\)\n```\n:::'
    )
    expect(container.querySelector('figcaption')).toHaveTextContent('Code 1 Program')
    expect(container.querySelector('code')).toHaveTextContent(':cite[3] $x$ \\(y\\)')
    expect(container.querySelector('.katex')).toBeNull()
    expect(container.querySelector('a')).toBeNull()
  })

  it('preserves a language-free fence literally without inventing a language', () => {
    const { container } = view('```\n:cite[1] $x$\n```')
    expect(container.querySelector('pre code')).toHaveTextContent(':cite[1] $x$')
    expect(container.querySelector('[data-language]')).toBeNull()
  })

  it('links forward equations within a turn and leaves missing targets as text', () => {
    const content =
      ':eqref[式 (1)]{n="1"}; :eqref[上式]; :eqref[未找到]{n="9"}\n\n$$\nx=2\\tag{1}\n$$'
    const { container } = view(content)
    const id = presentationId('turn-a', 'equation', '1')
    const reference = screen.getByRole('link', { name: '式 (1)' })
    expect(reference).toHaveAttribute('href', `#${id}`)
    expect(reference).toHaveClass('presentation-eqref')
    expect(reference.tagName).toBe('A')
    expect(container.querySelectorAll('a')).toHaveLength(1)
    expect(container).toHaveTextContent('上式')
    expect(container).toHaveTextContent('未找到')
    const equation = document.getElementById(id)!
    expect(equation.querySelector('.katex-display')).toBeTruthy()
    fireEvent.mouseEnter(reference)
    expect(equation).toHaveAttribute('data-referenced')
    fireEvent.mouseLeave(reference)
    expect(equation).not.toHaveAttribute('data-referenced')
    fireEvent.focus(reference)
    expect(equation).toHaveAttribute('data-referenced')
    fireEvent.blur(reference)
    fireEvent.click(reference)
    expect(equation).toHaveClass('citation-entry-emphasis')
  })

  it('keeps an unnumbered display equation without a reference anchor', () => {
    const { container } = view('$$\nx=2\n$$')
    expect(container.querySelector('.katex-display')).toBeTruthy()
    expect(container.querySelector('.presentation-equation')).toBeNull()
    expect(container.querySelector('[id*="-equation-"]')).toBeNull()
  })

  it('shares equation targets across segments while keeping turns separate', () => {
    const whole = '$$\nx=2\\tag{2}\n$$'
    view(':eqref[Equation]{n=2}', { turnContent: whole })
    view(whole, { scope: 'turn-b' })
    expect(screen.getByRole('link', { name: 'Equation' })).toHaveAttribute(
      'href',
      `#${presentationId('turn-a', 'equation', '2')}`
    )
    expect(document.getElementById(presentationId('turn-b', 'equation', '2'))).toBeTruthy()
  })

  it('renders exercise labels as text, with inline math', () => {
    const { container } = view(':exercise[Try $x$]{id="synthetic"}')
    expect(container.querySelector('a')).toBeNull()
    expect(container.querySelector('.katex')).toBeTruthy()
    expect(container).toHaveTextContent('Try')
  })

  it.each(['pending', 'ready', 'failed'])('renders the %s visualization placeholder', status => {
    view(`::viz[Diagram $x$]{handle="synthetic" status=${status}}`)
    const placeholder = screen.getByRole('status')
    expect(placeholder).toHaveAttribute('data-viz-status', status)
    expect(placeholder).toHaveAttribute('aria-busy', String(status === 'pending'))
    expect(placeholder).toHaveTextContent('Diagram')
    expect(placeholder.querySelector('.katex')).toBeTruthy()
  })

  it.each([
    [':exercise[Exercise label]', 'Exercise label'],
    ['::figure[Figure label]{n=1}', 'Figure label'],
    ['::viz[Viz label]{status=ready}', 'Viz label'],
    ['::ref[Reference label]', 'Reference label'],
    [':::table[Wrapper title]\nBody **text**', 'Body text'],
  ])('falls back generically for %s', (input, expected) => {
    const { container } = view(input)
    expect(container).toHaveTextContent(expected)
    expect(container).not.toHaveTextContent('Wrapper title')
    expect(container.querySelector('img, [role=status]')).toBeNull()
  })

  it('uses fixed headings during streaming', () => {
    const content = '# One\n\n## Two\n\n### Three\n\n#### Four\n\n##### Five'
    const { container, rerender } = view(content, { streaming: true })
    const expected = ['H3', 'H4', 'H4', 'H4', 'H4']
    expect([...container.querySelectorAll('h3,h4')].map(node => node.tagName)).toEqual(expected)
    rerender(<PresentationRenderer content={content} scope="turn-a" />)
    expect([...container.querySelectorAll('h3,h4')].map(node => node.tagName)).toEqual(expected)
  })

  it('uses strict math recognition next to full-width punctuation', () => {
    const content =
      '其中，$\\text{氨基酸}$ 和 $\\text{tRNA}$ 为反应底物，$ATP$ 为腺苷三磷酸，$PPi$ 为焦磷酸。'
    const { container, rerender } = view(content, { streaming: true })
    const expected = ['\\text{氨基酸}', '\\text{tRNA}', 'ATP', 'PPi']
    const assertMath = () => {
      expect(container.querySelectorAll('.katex')).toHaveLength(expected.length)
      expect(
        [...container.querySelectorAll('annotation[encoding="application/x-tex"]')].map(
          node => node.textContent
        )
      ).toEqual(expected)
      expect(container).not.toHaveTextContent('$')
      expect(container).toHaveTextContent('其中，')
      expect(container).toHaveTextContent('为焦磷酸。')
    }
    assertMath()
    rerender(<PresentationRenderer content={content} scope="turn-a" />)
    assertMath()
  })

  it('renders aligned math and mhchem without exposing parser errors', () => {
    const { container } = view(
      '$\\ce{H2SO4}$\n\n$$\n\\begin{aligned}a&=1\\\\b&=2\\end{aligned}\\tag{1}\n$$\n\n$\\notARealCommand$'
    )
    expect(container.querySelectorAll('.katex')).toHaveLength(2)
    expect(container.querySelector('.katex-error, [title]')).toBeNull()
    expect(container).toHaveTextContent('\\notARealCommand')
  })

  it('keeps strict links, HTML and legacy images passive', () => {
    const { container } = view(
      '[Link](https://example.invalid)\n\n![Image](/presentation-demo.svg)\n\n<script>bad()</script>\n\n~~Text~~\n\n- [x] Task'
    )
    expect(container.querySelector('a, img, script, del, input')).toBeNull()
    expect(container).toHaveTextContent('Link')
    expect(container).toHaveTextContent('Image')
  })

  it('retains mounted images across appended prose and late source updates', () => {
    const content =
      '::figure[Synthetic image]{n=1 label="Figure 1" src="/presentation-demo.svg"}\n\n:cite[1]'
    const { container, rerender } = view(content, { streaming: true })
    const image = container.querySelector('img')
    rerender(
      <PresentationRenderer
        content={`${content}\n\nMore text`}
        scope="turn-a"
        citationVersion="late"
        citationLinkFor={() => ({ href: 'https://example.invalid/1' })}
      />
    )
    expect(container.querySelector('img')).toBe(image)
    expect(screen.getByRole('link', { name: '1' })).toHaveAttribute(
      'href',
      'https://example.invalid/1'
    )
  })

  it('converges from streaming prefixes to the complete static rendering', () => {
    const input =
      ':cite[1]{loc="p. 3"}\n\n::viz[Diagram]{handle="synthetic" status=ready}\n\n$$\nx=2\\tag{2}\n$$'
    const { container, rerender } = view('', { streaming: true })
    for (let length = 0; length <= input.length; length++) {
      rerender(<PresentationRenderer content={input.slice(0, length)} scope="turn-a" streaming />)
    }
    const streamed = container.innerHTML
    rerender(<PresentationRenderer content={input} scope="turn-a" />)
    expect(container.innerHTML).toBe(streamed)
  })

  it('renders the complete synthetic review fixture', () => {
    const { container } = view(PRESENTATION_DEMO)
    expect(container.querySelectorAll('[role=status]')).toHaveLength(3)
    expect(container.querySelectorAll('figure')).toHaveLength(3)
    expect(container.querySelector('.katex-display')).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'References' })).toBeVisible()
    const literals = [...container.querySelectorAll('div.whitespace-pre-wrap')]
    expect(literals.map(node => node.textContent)).toContain(
      ':::future[Literal wrapper title]\nLiteral container source with $x=2$.\n:::'
    )
    expect(literals.map(node => node.textContent)).toContain(':::future[Title]\nBody\n:::')
    expect(literals.every(node => !node.querySelector('.katex'))).toBe(true)
  })
})
