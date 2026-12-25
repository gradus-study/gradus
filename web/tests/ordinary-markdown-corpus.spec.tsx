// MIT-licensed project file (not derived from DeepTutor sources).
import { readFileSync, readdirSync } from 'node:fs'
import type { ComponentProps } from 'react'
import ts from 'typescript'
import { render, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import AssistantResponse from '@/components/common/AssistantResponse'
import { TutorPresentationProvider } from '@/components/common/presentation/PresentationContext'
import { initI18n } from '@/i18n/init'
import type { StreamEvent } from '@/features/chat/model/protocol'
import {
  COLON_MATH_CASES,
  ESCAPED_BRACKET_CASES,
  INLINE_CODE_DIRECTIVE_CASE,
  TABLE_PIPE_CASES,
} from './presentation-review-cases'

// The syntax highlighter requires the app shell; Markdown preprocessing stays real.
vi.mock('@/components/common/RichCodeBlock', () => ({
  default: ({ raw }: { raw: string }) => (
    <pre>
      <code>{raw}</code>
    </pre>
  ),
}))

// The renderer's math and HTML plugins load after it mounts. A snapshot taken before they are in
// differs from the next one, so record what was asked for and what has run.
const html = vi.hoisted(() => ({ asked: false, ran: false }))

vi.mock('@/components/common/RichMarkdownRenderer', async importOriginal => {
  const { default: Rich } =
    await importOriginal<typeof import('@/components/common/RichMarkdownRenderer')>()
  return {
    default: (props: ComponentProps<typeof Rich>) => {
      if (props.allowHtml) html.asked = true
      return <Rich {...props} readinessMarkers />
    },
  }
})

vi.mock('rehype-raw', async importOriginal => {
  const { default: raw } = await importOriginal<typeof import('rehype-raw')>()
  return {
    default: function (this: unknown, ...args: Parameters<typeof raw>) {
      html.ran = true
      return raw.apply(this as never, args)
    },
  }
})

initI18n('zh')

const corpus = new Set([
  ...COLON_MATH_CASES.map(([source]) => source),
  ...TABLE_PIPE_CASES,
  ...ESCAPED_BRACKET_CASES,
  INLINE_CODE_DIRECTIVE_CASE,
  '> :::future[Title]\n> Body\n> :::',
  ':::future[Ignored wrapper title]\nVisible container body with $x=2$.\n:::',
  '中文**，重点**内容',
  '**注意： **这是重点',
  '<think>内部推理</think>\n中文**，重点**内容\n[Generated artifacts: result.png]',
  '<think>未结束的推理',
  '[Generated artifacts: result.png]',
  'Outside [1].\n\n:::future\nInside [1].\n:::',
  '> :::future[Title]\n> Inside [1]\n> :::',
  ':::cite[Title]\nInside [1].\n:::',
  'Text :future[See [1]] end.',
  String.raw`Text :future[See \(x+y\)] end.`,
  '[TOC]\n\n# 标题 :cite[1]\n\n正文',
  '$5:total $10',
  'Outside [1].',
  '![Figure 1 Synthetic image](/presentation-demo.svg)\n\nFigure 1. Synthetic image',
])

for (const filename of readdirSync(`${process.cwd()}/tests`)) {
  if (!/(?:latex|math|markdown|presentation).*\.(?:test|spec)\.tsx?$/.test(filename)) continue
  const file = ts.createSourceFile(
    filename,
    readFileSync(`${process.cwd()}/tests/${filename}`, 'utf8'),
    ts.ScriptTarget.Latest,
    true,
    filename.endsWith('tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  )
  function visit(node: ts.Node) {
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      const value =
        ts.isTaggedTemplateExpression(node.parent) && node.parent.tag.getText(file) === 'String.raw'
          ? node.getText(file).slice(1, -1)
          : node.text
      if (/[$\\]/.test(value) && !/:[A-Za-z][\w-]*[\[{]/.test(value)) corpus.add(value)
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
}

for (const formula of [...corpus]) {
  if (/^\$(?!\$)[^\n]+\$$/.test(formula))
    corpus.add(`| 公式 | 说明 |\n| --- | --- |\n| ${formula} | z |`)
}

const events: StreamEvent[] = [
  {
    type: 'sources',
    timestamp: 0,
    stage: 'responding',
    source: 'tm_mastery',
    content: '',
    metadata: {
      sources: [{ type: 'web', url: 'https://example.invalid/source', title: 'Source' }],
    },
  },
]

describe.each(['zh', 'en'])('ordinary-message corpus in %s', language => {
  it.each([...corpus])('matches the ordinary AssistantResponse output: %j', async input => {
    const response = (capability?: string, isStreaming = false) => (
      <TutorPresentationProvider capability={capability} turnContent={input}>
        <AssistantResponse
          content={input}
          language={language}
          events={events}
          isStreaming={isStreaming}
        />
      </TutorPresentationProvider>
    )
    html.asked = html.ran = false
    const { container, rerender, unmount } = render(response())
    // Reuse the mounted subtree so useId-based anchors have identical scopes.
    await waitFor(() => {
      if (input.trim() && !/^(?:<think>|\[Generated artifacts:)/.test(input))
        expect(container.querySelector('.md-renderer')).not.toBeNull()
      expect(container.querySelector('[data-md-math="pending"]')).toBeNull()
      expect(html.ran).toBe(html.asked)
    })
    const ordinary = container.innerHTML
    rerender(response('chat'))
    expect(container.innerHTML).toBe(ordinary)
    expect(container.querySelector('.presentation-renderer')).toBeNull()
    rerender(response(undefined, true))
    const streaming = container.innerHTML
    rerender(response('chat', true))
    expect(container.innerHTML).toBe(streaming)
    unmount()
  })

  it('keeps repaired strong emphasis and positional citation links on the ordinary path', () => {
    const { container } = render(
      <TutorPresentationProvider capability="chat" turnContent="">
        <AssistantResponse
          content={'中文**，重点**内容\n\n**注意： **这是重点\n\nOutside [1].'}
          language="zh"
          events={events}
        />
      </TutorPresentationProvider>
    )
    expect([...container.querySelectorAll('strong')].map(node => node.textContent)).toEqual([
      '，重点',
      '注意：',
    ])
    expect(container.querySelector('a')).toHaveAttribute('href', 'https://example.invalid/source')
  })
})
