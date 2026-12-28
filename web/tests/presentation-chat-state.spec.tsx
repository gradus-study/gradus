// MIT-licensed project file (not derived from DeepTutor sources).
import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AssistantResponse from '@/components/common/AssistantResponse'
import { TutorPresentationProvider } from '@/components/common/presentation/PresentationContext'
import { RESPONSE_LANGUAGE_STORAGE_KEY } from '@/context/app-shell-storage'
import { ChatStateAdapterProvider, useChatStateAdapter } from '@/features/chat/ChatStateAdapter'
import { parsePresentation, preparePresentation } from '@/core/answer/presentation/parse'
import type { StreamEvent } from '@/core/turn/protocol'
import { initI18n } from '@/i18n/init'

const NOW = Date.UTC(2026, 11, 27, 3, 4, 5)
initI18n('zh')

const presentationFixture = vi.hoisted(() => ({
  render: vi.fn(({ content }: { content: string }) => content),
}))

vi.mock('next/dynamic', () => ({
  default: () => presentationFixture.render,
}))

const fixture = vi.hoisted(() => ({
  getSession: vi.fn(),
  emit: undefined as undefined | ((event: StreamEvent) => void),
}))

vi.mock('@/lib/session-api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/session-api')>()),
  getSession: fixture.getSession,
}))

vi.mock('@/core/turn/UnifiedTurnClient', () => ({
  UnifiedTurnClient: class {
    constructor(emit: (event: StreamEvent) => void) {
      fixture.emit = emit
    }
    connected = true
    connect() {}
    disconnect() {}
    send() {}
    setResumeState() {}
  },
}))

function Harness() {
  const { state, loadSession } = useChatStateAdapter()
  const message = state.messages.at(-1)
  return (
    <>
      <button onClick={() => void loadSession('s1')}>Load</button>
      <output data-testid="content">{JSON.stringify(message?.content)}</output>
      <output data-testid="raw">{JSON.stringify(message?.rawContent)}</output>
      <output data-testid="streaming">{String(state.isStreaming)}</output>
      <TutorPresentationProvider
        capability={message?.capability}
        answeredBy={message?.answeredBy}
        turnContent={message?.content ?? ''}
      >
        <AssistantResponse
          content={message?.content ?? ''}
          isStreaming={state.isStreaming}
          language={state.language}
        />
      </TutorPresentationProvider>
    </>
  )
}

function event(type: StreamEvent['type'], content: string, seq: number): StreamEvent {
  return {
    type,
    content,
    seq,
    source: 'chat',
    stage: 'responding',
    timestamp: 1,
    turn_id: 't1',
    metadata:
      type === 'done' ? { status: 'completed', user_message_id: 1, assistant_message_id: 2 } : {},
  }
}

async function load(
  capability: string,
  content: string,
  running = false,
  metadata: Record<string, unknown> = {}
) {
  fixture.getSession.mockResolvedValue({
    id: 's1',
    session_id: 's1',
    title: 'Presentation regression',
    created_at: 1,
    updated_at: NOW,
    status: running ? 'running' : 'completed',
    active_turns: running ? [{ turn_id: 't1', status: 'running' }] : [],
    preferences: { capability, workspace_mode: 'mastery_path', language: 'zh' },
    messages: [
      {
        id: 1,
        role: 'user',
        content: 'Explain',
        parent_message_id: null,
      },
      {
        id: 2,
        role: 'assistant',
        content,
        capability,
        metadata,
        parent_message_id: 1,
        events: running ? [event('stage_start', '', 0)] : [],
      },
    ],
  })
  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>
  )
  await act(async () => screen.getByRole('button', { name: 'Load' }).click())
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  localStorage.clear()
  sessionStorage.clear()
  localStorage.setItem(RESPONSE_LANGUAGE_STORAGE_KEY, 'zh')
  fixture.getSession.mockReset()
  fixture.emit = undefined
})
afterEach(() => vi.useRealTimers())

describe.each(['chat', 'mastery_path'])('%s markdown pipeline', capability => {
  it('repairs Chinese emphasis during streaming append', async () => {
    await load(capability, '', true)
    expect(fixture.emit).toBeTypeOf('function')
    await act(async () => fixture.emit!(event('content', '中文**，重点**内容\n', 1)))
    await act(async () => fixture.emit!(event('content', '下一行', 2)))
    expect(screen.getByTestId('streaming')).toHaveTextContent('true')
    expect(screen.getByTestId('raw').textContent).toBe(JSON.stringify('中文**，重点**内容\n下一行'))
    expect(screen.getByTestId('content').textContent).toBe(
      JSON.stringify('中文 **，重点** 内容\n下一行')
    )
    await waitFor(() => expect(document.querySelector('strong')).toHaveTextContent('，重点'))
    await act(async () => fixture.emit!(event('done', '', 3)))
    expect(screen.getByTestId('streaming')).toHaveTextContent('false')
    expect(screen.getByTestId('content').textContent).toBe(
      JSON.stringify('中文 **，重点** 内容\n下一行')
    )
  })

  it('settles the unfinished final line when streaming ends', async () => {
    await load(capability, '', true)
    await act(async () => fixture.emit!(event('content', '中文**，重点**内容\n', 1)))
    await act(async () => fixture.emit!(event('content', '下一行', 2)))
    await act(async () => fixture.emit!(event('content', '\n', 3)))
    await act(async () => fixture.emit!(event('content', '中文**，重点**内容', 4)))
    expect(screen.getByTestId('content').textContent).toContain('下一行\\n中文**，重点**内容')
    await act(async () => fixture.emit!(event('done', '', 5)))
    expect(screen.getByTestId('streaming')).toHaveTextContent('false')
    expect(screen.getByTestId('content').textContent).toBe(
      JSON.stringify('中文 **，重点** 内容\n下一行\n中文 **，重点** 内容')
    )
    expect([...document.querySelectorAll('strong')].map(node => node.textContent)).toEqual([
      '，重点',
      '，重点',
    ])
  })

  it.each([
    ['\u200B**注意： **这是重点', '**注意： **这是重点', '注意：'],
    ['<!-- c -->**注意： **这是重点', '**注意： **这是重点', '注意：'],
    ['中文\u200B**，重点**内容', '中文**，重点**内容', '，重点'],
  ])('normalizes hydrated history before emphasis repair: %j', async (raw, normalized, strong) => {
    await load(capability, raw)
    expect(screen.getByTestId('content').textContent).toBe(JSON.stringify(normalized))
    expect(document.querySelector('strong')).toHaveTextContent(strong)
  })
})

describe('strict presentation chat pipeline', () => {
  it.each(['streaming', 'done'] as const)(
    'renders CJK strong spans correctly at %s, matching repaired history',
    async phase => {
      const chunks = ['用*', '*散列（hashing）*', '*会不会更好，……而**槽位（slot）', '**则是……']
      const raw = chunks.join('')
      await load('tm_mastery', '', true)
      for (const [index, chunk] of chunks.entries()) {
        await act(async () => fixture.emit!(event('content', chunk, index + 1)))
      }
      if (phase === 'done') await act(async () => fixture.emit!(event('done', '', 5)))
      expect(screen.getByTestId('streaming')).toHaveTextContent(String(phase === 'streaming'))
      const repaired = preparePresentation(raw, 'zh')
      const tree = parsePresentation(repaired)
      const strong = (node: import('@/core/answer/presentation/types').PresentationNode): string[] => [
        ...(node.type === 'strong'
          ? [node.children?.map(child => child.value ?? '').join('') ?? '']
          : []),
        ...(node.children?.flatMap(child => strong(child)) ?? []),
      ]
      expect(strong(tree)).toEqual(['散列（hashing）', '槽位（slot）'])
      expect(repaired).not.toContain('）**则')
      expect(repaired.match(/\*\*/g)).toHaveLength(4)
      expect(screen.getByTestId('raw').textContent).toBe(JSON.stringify(raw))
      expect(screen.getByTestId('content').textContent).toBe(JSON.stringify(raw))
    }
  )

  it('preserves raw content during streaming append and stream end', async () => {
    await load('tm_mastery', '', true)
    await act(async () => fixture.emit!(event('content', '中文**，重点**内容\n', 1)))
    await act(async () => fixture.emit!(event('content', '下一行', 2)))
    const expected = JSON.stringify('中文**，重点**内容\n下一行')
    expect(screen.getByTestId('content').textContent).toBe(expected)
    await act(async () => fixture.emit!(event('done', '', 3)))
    expect(screen.getByTestId('content').textContent).toBe(expected)
  })

  it.each([
    '\u200B**注意： **这是重点',
    '<!-- c -->**注意： **这是重点',
    '中文\u200B**，重点**内容',
  ])('preserves raw hydrated history: %j', async raw => {
    await load('tm_mastery', raw)
    expect(screen.getByTestId('content').textContent).toBe(JSON.stringify(raw))
  })
})

describe('a turn that academic affairs finished', () => {
  const answer = '见 [教务处](https://example.edu/a)。\n\n中文**，重点**内容'

  function expectOrdinaryAnswer() {
    expect(presentationFixture.render).not.toHaveBeenCalled()
    expect(document.querySelector('[data-presentation-mode]')).toBeNull()
  }

  it('is shown as an ordinary answer while it streams and once it ends', async () => {
    await load('tm_mastery', '', true)
    presentationFixture.render.mockClear()
    const academic = { source: 'academic' }
    await act(async () => fixture.emit!({ ...event('progress', '', 1), ...academic }))
    await act(async () => fixture.emit!({ ...event('content', `${answer}\n`, 2), ...academic }))
    expect(screen.getByTestId('streaming')).toHaveTextContent('true')
    expectOrdinaryAnswer()
    expect(screen.getByTestId('content').textContent).toContain('中文 **，重点** 内容')
    // The terminal event names the capability of the turn.
    await act(async () => fixture.emit!({ ...event('done', '', 3), source: 'tm_mastery' }))
    expect(screen.getByTestId('streaming')).toHaveTextContent('false')
    expectOrdinaryAnswer()
  })

  it('is shown as an ordinary answer when the conversation is opened again', async () => {
    presentationFixture.render.mockClear()
    await load('tm_mastery', `\u200B${answer}`, false, { answered_by: 'academic' })
    expectOrdinaryAnswer()
    expect(screen.getByTestId('content').textContent).toBe(JSON.stringify(answer))
  })
})
