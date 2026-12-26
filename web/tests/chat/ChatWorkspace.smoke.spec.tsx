// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useEffect } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { initI18n } from '@/i18n/init'
import AssistantResponse from '@/components/common/AssistantResponse'
import { GRADUS_HEADER_ACTION_LABELS } from '../tm-header-actions'
import {
  ReaderTabProvider,
  useReaderTabOpener,
  type ReaderTabController,
} from '@/context/ReaderTabContext'
import type { ChatState, MessageItem } from '@/features/chat/ChatStateAdapter'
import type { StreamEvent } from '@/features/chat/model/protocol'
import { readerPageRoute } from '@/lib/learning-routes'
import { encodeReaderBookId } from '@/lib/reader'
import { updateSessionOrganization } from '@/lib/session-api'
import type { SessionSummary } from '@/lib/session-api'
import * as photoUpload from '@/core/composer/photos'
import { isKnowledgeBaseGone, listKnowledgeBases } from '@/features/knowledge/api/catalog'
import { getEnabledOptionalTools } from '@/lib/tools-settings'

initI18n('en')

/**
 * Smoke coverage for the chat home surface (DT-21 top-15 gap #2).
 *
 * The page has never been imported by any vitest file, so its streaming
 * state machine and the submission-failure banner had no regression
 * protection. These tests mount the real ChatWorkspace with the
 * ChatStateAdapter mocked at its boundary: state transitions are injected
 * the way the adapter's provider would deliver them (rerender with the
 * next state), while heavy leaf surfaces (composer, message list,
 * pickers via next/dynamic) stay as capturing stubs so the file under
 * test is ChatWorkspace's own wiring.
 */

const fixture = vi.hoisted(() => ({
  adapter: {
    state: null as unknown as ChatState,
    setTools: vi.fn(),
    setCapability: vi.fn(),
    configureSession: vi.fn(),
    setKBs: vi.fn(),
    setLLMSelection: vi.fn(),
    setPersonaSelection: vi.fn(),
    setAnswerBy: vi.fn(),
    setResourceSelection: vi.fn(),
    sendMessage: vi.fn(),
    queueMessage: vi.fn(),
    withdrawQueuedMessage: vi.fn(),
    cancelStreamingTurn: vi.fn(),
    submitUserReply: vi.fn(async () => true),
    regenerateLastMessage: vi.fn(),
    resendLastMessage: vi.fn(),
    deleteTurn: vi.fn(async () => ({
      detachedThreadIds: [] as string[],
      deletedMessageIds: [] as number[],
    })),
    editMessage: vi.fn(),
    switchBranch: vi.fn(),
    newSession: vi.fn(() => 'draft:general'),
    loadSession: vi.fn(async () => []),
    showCachedSession: vi.fn(() => false),
    loadMessageTrace: vi.fn(async () => undefined),
    releaseMessageTrace: vi.fn(),
    renameSessionTitle: vi.fn(async () => undefined),
    setMasteryPathId: vi.fn(),
  },
  routeSessionId: null as string | null,
  composerProps: null as Record<string, unknown> | null,
  chipProps: null as Record<string, unknown> | null,
  listProps: null as {
    messages: MessageItem[]
    conversationKey?: string
    isStreaming: boolean
    canResendLastTurn: boolean
    onDetachThread?: (thread: SessionSummary) => Promise<void>
    onDeleteTurn?: (messageId: number) => void | Promise<void>
    onRetryTurn?: (userMessage: MessageItem) => void
  } | null,
  setActiveSessionId: vi.fn(),
  viewer: {
    openFileTab: vi.fn(),
    openWebTab: vi.fn(),
    openMarkdownNoteTab: vi.fn(),
    openComposeTab: vi.fn(),
    closeComposeTab: vi.fn(),
    openQuizFollowupTab: vi.fn(),
    openSideChatTab: vi.fn(),
    openSideChatThread: vi.fn(),
    closeSideChatThread: vi.fn(),
    clearSideChatSource: vi.fn(),
    openGeogebraTab: vi.fn(),
    openSubagentTab: vi.fn(),
    focusActivityHome: vi.fn(),
  },
}))

vi.mock('@/features/chat/ChatStateAdapter', () => ({
  useChatStateAdapter: () => fixture.adapter,
}))

vi.mock('@/features/chat/controllers/useChatRouteSession', () => ({
  useChatRouteSession: () => ({
    sessionId: fixture.routeSessionId,
    router: { push: vi.fn(), replace: vi.fn() },
  }),
}))

vi.mock('next/navigation', async importOriginal => {
  const actual = await importOriginal<typeof import('next/navigation')>()
  return {
    ...actual,
    useSearchParams: () => new URLSearchParams(''),
  }
})

vi.mock('next/dynamic', () => ({
  // ChatWorkspace mounts pickers/modals off-screen via next/dynamic; a null
  // stub keeps their trees out of the smoke run without touching the shell.
  default: () => () => null,
}))

// The viewer is a separate surface with its own suite; here its imperative
// handle is a spy so ChatWorkspace's calls into it stay observable.
vi.mock('@/components/chat/home/LazySessionViewerPanel', async () => {
  const { forwardRef, useImperativeHandle } = await import('react')
  return {
    default: forwardRef(function StubViewer(_props: unknown, ref) {
      useImperativeHandle(ref, () => fixture.viewer as never, [])
      return null
    }),
  }
})

vi.mock('@/features/capabilities/useCapabilityCatalog', () => ({
  useCapabilityCatalog: () => ({
    capabilities: [
      {
        value: '',
        label: 'Chat',
        description: '',
        allowedTools: ['web_search', 'reason'],
        defaultTools: [],
      },
    ],
    visibleCapabilities: [{ value: '', label: 'Chat', description: '', allowedTools: [] }],
    isLoading: false,
  }),
}))

vi.mock('@/context/AppShellContext', () => ({
  useAppShell: () => ({
    setActiveSessionId: fixture.setActiveSessionId,
    language: 'en',
  }),
}))

vi.mock('@/hooks/useChatWorkspaces', () => ({
  useChatWorkspaces: () => ({ workspaces: [], error: '' }),
}))

vi.mock('@/hooks/useWorkspaceBinding', () => ({
  useWorkspaceBinding: () => ({
    selectWorkspace: vi.fn(),
    error: '',
    pending: false,
  }),
}))

vi.mock('@/hooks/useComposerResources', () => ({
  useComposerResources: () => ({ skills: [], mcp: [] }),
}))

vi.mock('@/hooks/useLLMOptions', () => ({
  useLLMOptions: () => ({
    options: [],
    activeDefault: null,
    loading: false,
    error: '',
    refresh: vi.fn(),
  }),
}))

vi.mock('@/hooks/useContextBudget', () => ({
  useContextBudget: () => null,
}))


vi.mock('@/lib/session-api', () => ({
  updateSessionOrganization: vi.fn(async () => ({})),
  getSessionOrganization: vi.fn(async (sessionId: string) => ({
    session_id: sessionId,
    title: '',
    preferences: {},
  })),
  deleteSession: vi.fn(async () => undefined),
  listSessionThreads: vi.fn(async () => []),
}))

vi.mock('@/features/knowledge/api/catalog', () => ({
  isKnowledgeBaseGone: vi.fn(async () => false),
  listKnowledgeBases: vi.fn(async () => []),
}))

vi.mock('@/lib/subagents-api', () => ({
  getSubagentSettings: vi.fn(async () => ({ consult_budget: 3 })),
}))

vi.mock('@/lib/tools-settings', () => ({
  getEnabledOptionalTools: vi.fn(async () => []),
  invalidateEnabledOptionalToolsCache: vi.fn(),
}))

vi.mock('@/lib/notifications', () => ({
  notify: vi.fn(),
}))

// The Gradus header's course chip and web search switch read their own
// endpoints; they have their own tests (tests/tm-chat-page.spec.tsx).
vi.mock('@/features/ui-layout/tm/course/CourseChip', () => ({
  CourseChip: (props: Record<string, unknown>) => {
    fixture.chipProps = props
    return null
  },
}))
vi.mock('@/lib/web-search-tool', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/web-search-tool')>()),
  fetchWebSearchTool: vi.fn(async () => ({ available: false, enabled: false })),
}))

vi.mock('@/lib/chat-export', () => ({
  downloadChatMarkdown: vi.fn(),
}))

vi.mock('@/components/chat/home/ChatComposer', () => ({
  default: (
    props: Record<string, unknown> & {
      isStreaming?: boolean
      onSend?: (content: string) => void
    }
  ) => {
    fixture.composerProps = props
    return (
      <div data-testid="composer" data-streaming={props.isStreaming ? 'true' : 'false'}>
        <button type="button" onClick={() => props.onSend?.('Explain photosynthesis')}>
          Send
        </button>
      </div>
    )
  },
}))

vi.mock('@/features/chat/messages', () => ({
  ChatMessageList: (props: {
    messages: MessageItem[]
    conversationKey?: string
    isStreaming: boolean
    canResendLastTurn: boolean
    onDeleteTurn?: (messageId: number) => void | Promise<void>
    onRetryTurn?: (userMessage: MessageItem) => void
  }) => {
    fixture.listProps = props
    return (
      <div data-testid="message-list" data-streaming={props.isStreaming ? 'true' : 'false'}>
        {props.messages.map((message, index) => (
          <div key={message.id ?? index} data-role={message.role}>
            {message.content}
          </div>
        ))}
      </div>
    )
  },
}))

vi.mock('@/components/chat/home/TurnNavigator', () => ({
  TurnNavigator: () => null,
}))

vi.mock('@/components/chat/preview/FilePreviewDrawer', () => ({
  default: () => null,
}))



const { default: ChatWorkspace, ReaderTabBridge } = await import(
  '@/features/chat/components/ChatWorkspace'
)

function ReaderTabControllerProbe({
  onReady,
}: {
  onReady: (controller: ReaderTabController) => void
}) {
  const controller = useReaderTabOpener()
  useEffect(() => {
    if (controller) onReady(controller)
  }, [controller, onReady])
  return null
}

function emptyChatState(): ChatState {
  return {
    sessionKey: 'draft:general',
    sessionId: null,
    sessionTitle: '',
    enabledTools: [],
    activeCapability: '',
    workspaceMode: null,
    knowledgeBases: [],
    llmSelection: null,
    masteryPathId: null,
    masterySessionMode: null,
    createTarget: null,
    workspaceId: null,
    personaSelection: '',
    answerBy: null,
    resourceSelection: { skills: [], mcp: [] },
    messages: [],
    isStreaming: false,
    currentStage: '',
    language: 'en',
    selectedBranches: {},
    isOtherVersionRunning: false,
    unsentEdit: null,
    lastTurnFailed: false,
    submissionFailed: false,
    submissionNeedsReview: false,
    submissionNotSaved: false,
    queuedMessages: [],
  }
}

function streamEvent(
  type: StreamEvent['type'],
  content: string,
  extra: Partial<StreamEvent> = {}
): StreamEvent {
  return {
    type,
    source: 'chat',
    stage: 'responding',
    content,
    timestamp: Date.now() / 1000,
    ...extra,
  } as StreamEvent
}

function renderWorkspace() {
  return render(<ChatWorkspace />)
}

/** Move the mocked adapter to its next state the way its provider would. */
function applyState(patch: Partial<ChatState>) {
  fixture.adapter.state = { ...fixture.adapter.state, ...patch }
}

/** Let the page's choice of libraries reach the state, as the conversation store does. */
function writeToFixture() {
  fixture.adapter.setKBs.mockImplementation((knowledgeBases: string[]) => applyState({ knowledgeBases }))
  fixture.adapter.configureSession.mockImplementation((patch: Partial<ChatState>, key: string) => {
    if (key === fixture.adapter.state.sessionKey) applyState(patch)
  })
}

describe('ChatWorkspace smoke', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    fixture.routeSessionId = null
    fixture.composerProps = null
    fixture.listProps = null
    fixture.adapter.state = emptyChatState()
  })

  it('Gradus header actions: notes · side panel · ⋯ (the set the learning pages share)', async () => {
    renderWorkspace()
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalled())
    await act(async () => {})
    const actions = document.querySelector('[data-page-actions]')
    const labels = [...(actions?.querySelectorAll('button') ?? [])].map(button => button.getAttribute('aria-label'))
    expect(labels).toEqual(GRADUS_HEADER_ACTION_LABELS)
  })

  it('leaves the photos of a conversation behind when switching to another', async () => {
    const pending: { name: string; finish: () => void }[] = []
    vi.spyOn(photoUpload, 'preparePhoto').mockImplementation(
      file => new Promise(resolve => pending.push({ name: file.name, finish: () => resolve(file) })),
    )
    const paste = (...names: string[]) =>
      act(async () => {
        void (fixture.composerProps!.onPaste as (event: unknown) => void)({
          clipboardData: {
            items: names.map(name => ({
              kind: 'file',
              getAsFile: () => new File(['x'], name, { type: 'image/jpeg' }),
            })),
          },
          preventDefault: vi.fn(),
        })
      })
    const preparing = () => fixture.composerProps!.preparingAttachments
    const names = () =>
      (fixture.composerProps!.attachments as { filename: string }[]).map(item => item.filename)

    applyState({ sessionKey: 'a', sessionId: 'a' })
    fixture.routeSessionId = 'a'
    const view = renderWorkspace()
    await act(async () => {})
    await paste('a1.jpg', 'a2.jpg')
    expect(preparing()).toBe(true)

    applyState({ sessionKey: 'b', sessionId: 'b' })
    fixture.routeSessionId = 'b'
    await act(async () => view.rerender(<ChatWorkspace />))
    expect(preparing()).toBe(false)

    // The old work ends while the new conversation prepares a photo of its own.
    await paste('b1.jpg')
    await act(async () => pending[0].finish())
    expect(pending.map(item => item.name)).toEqual(['a1.jpg', 'b1.jpg', 'a2.jpg'])
    expect(preparing()).toBe(true)
    await act(async () => pending[2].finish())
    expect(preparing()).toBe(true)
    await act(async () => pending[1].finish())
    await waitFor(() => expect(names()).toEqual(['b1.jpg']))
    expect(preparing()).toBe(false)
  })

  it('keeps the libraries and tools it has when asking again fails', async () => {
    vi.mocked(listKnowledgeBases).mockResolvedValueOnce([{ name: 'calculus' }])
    vi.mocked(getEnabledOptionalTools).mockResolvedValueOnce(['reason'])
    applyState({ sessionId: 's1', knowledgeBases: ['calculus'] })
    const view = renderWorkspace()
    const shown = () => ({
      libraries: fixture.composerProps?.knowledgeBases,
      tools: fixture.adapter.setTools.mock.lastCall?.[0],
    })
    await waitFor(() => expect(shown()).toEqual({
      libraries: [{ name: 'calculus' }], tools: ['reason'],
    }))

    applyState({ enabledTools: ['reason'] })
    view.rerender(<ChatWorkspace />)

    vi.mocked(listKnowledgeBases).mockRejectedValueOnce(new Error('busy'))
    vi.mocked(getEnabledOptionalTools).mockRejectedValueOnce(new Error('busy'))
    await act(async () => void window.dispatchEvent(new Event('focus')))
    expect(getEnabledOptionalTools).toHaveBeenCalledTimes(2)
    expect(shown()).toEqual({ libraries: [{ name: 'calculus' }], tools: ['reason'] })
    expect(fixture.adapter.setKBs).not.toHaveBeenCalled()
  })

  it.each([
    ['cannot say', false, ['calculus', 'account:u-2:kb:Notes']],
    ['says that it is gone', true, ['calculus']],
  ])('with a library of another account missing from the list, the server %s', async (_, gone, kept) => {
    vi.mocked(listKnowledgeBases).mockResolvedValueOnce([{ name: 'calculus' }])
    vi.mocked(isKnowledgeBaseGone).mockResolvedValue(gone)
    writeToFixture()
    applyState({ sessionId: 's1', knowledgeBases: ['calculus', 'deleted', 'account:u-2:kb:Notes'] })
    const { rerender } = renderWorkspace()
    await act(async () => {})
    await act(async () => rerender(<ChatWorkspace />))
    await act(async () => rerender(<ChatWorkspace />))
    expect(fixture.adapter.state.knowledgeBases).toEqual(kept)
    expect(isKnowledgeBaseGone).toHaveBeenCalledWith('account:u-2:kb:Notes')
    expect(isKnowledgeBaseGone).not.toHaveBeenCalledWith('deleted')
  })

  it('leaves the conversation alone that was opened before the server answered', async () => {
    let answer!: (gone: boolean) => void
    vi.mocked(listKnowledgeBases).mockResolvedValueOnce([{ name: 'calculus' }])
    vi.mocked(isKnowledgeBaseGone).mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    writeToFixture()
    applyState({ sessionKey: 'a', sessionId: 'a', knowledgeBases: ['calculus', 'account:u-2:kb:Notes'] })
    renderWorkspace()
    await waitFor(() => expect(isKnowledgeBaseGone).toHaveBeenCalled())
    // The page has not been drawn again yet.
    applyState({ sessionKey: 'b', sessionId: 'b', knowledgeBases: ['algebra'] })
    await act(async () => answer(true))
    expect(fixture.adapter.state.knowledgeBases).toEqual(['algebra'])
    expect(fixture.adapter.configureSession).toHaveBeenCalledWith({ knowledgeBases: ['calculus'] }, 'a')
  })

  it('knows a new conversation by the same key once it is saved', async () => {
    const messages = [{ id: 1, role: 'user' as const, content: 'Why?' }]
    applyState({ sessionKey: 'draft', messages })
    const { rerender } = renderWorkspace()
    await act(async () => {})
    const keys = [fixture.listProps?.conversationKey]
    for (const state of [
      { sessionKey: 's1', sessionId: 's1', boundFromKey: 'draft' },
      { sessionKey: 's2', sessionId: 's2', boundFromKey: null },
    ]) {
      applyState(state)
      await act(async () => rerender(<ChatWorkspace />))
      keys.push(fixture.listProps?.conversationKey)
    }
    expect(keys).toEqual(['draft', 'draft', 's2'])
  })

  it('opens the conversation find bar with Ctrl/Cmd+F and closes it with Escape', async () => {
    applyState({
      sessionId: 's-find',
      messages: [
        {
          id: 1,
          role: 'user',
          content: 'Hello there',
          parentMessageId: null,
        } as MessageItem,
      ],
    })
    renderWorkspace()
    await act(async () => {})

    const findButton = screen.getByRole('button', {
      name: 'Find in this conversation',
    })
    expect(findButton).toHaveAttribute(
      'aria-keyshortcuts',
      'Control+F Meta+F',
    )

    // The shortcut works without clicking into the chat first.
    expect(
      fireEvent.keyDown(window, {
        key: 'f',
        code: 'KeyF',
        ctrlKey: true,
        metaKey: true,
      }),
    ).toBe(false)
    const searchbox = screen.getByRole('searchbox', {
      name: 'Find in this conversation',
    })
    expect(searchbox).toHaveFocus()

    // Focus can leave the bar (e.g. back to prose); the shortcut must return
    // it to the query instead of treating the already-open state as a no-op.
    searchbox.blur()
    expect(searchbox).not.toHaveFocus()
    expect(
      fireEvent.keyDown(window, {
        key: 'f',
        code: 'KeyF',
        ctrlKey: true,
        metaKey: true,
      }),
    ).toBe(false)
    expect(searchbox).toHaveFocus()

    // The header button is the same entry point and must re-focus as well.
    searchbox.blur()
    fireEvent.click(findButton)
    expect(searchbox).toHaveFocus()

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(
      screen.queryByRole('searchbox', { name: 'Find in this conversation' }),
    ).toBeNull()
  })

  it('offers jump to latest as an icon-only button with an accessible label', async () => {
    const viewport = vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(200)
    const content = vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(1000)
    applyState({
      sessionId: 's-jump',
      messages: [
        {
          id: 1,
          role: 'user',
          content: 'Hello there',
          parentMessageId: null,
        } as MessageItem,
      ],
    })
    const view = renderWorkspace()
    await act(async () => {})

    const scroll = document.querySelector('[data-chat-scroll-root]') as HTMLElement
    scroll.scrollTop = 0
    fireEvent.scroll(scroll)

    const jump = await screen.findByRole('button', { name: 'Jump to latest' })
    expect(jump).toHaveAttribute('aria-label', 'Jump to latest')
    // Icon-only: the label lives on the button, not in visible text.
    expect(jump).toHaveTextContent('')

    fireEvent.click(jump)
    expect(
      screen.queryByRole('button', { name: 'Jump to latest' }),
    ).toBeNull()
    view.unmount()
    viewport.mockRestore()
    content.mockRestore()
  })

  it('wires the composer expand to the sidebar Compose tab', async () => {
    renderWorkspace()
    await waitFor(() => expect(fixture.composerProps).not.toBeNull())

    const open = fixture.composerProps?.onOpenComposeTab
    const close = fixture.composerProps?.onCloseComposeTab
    expect(open).toBeTypeOf('function')
    expect(close).toBeTypeOf('function')
    expect(fixture.composerProps?.composeTab).toEqual({
      open: false,
      owner: null,
      active: false,
    })

    act(() => (open as () => void)())
    expect(fixture.viewer.openComposeTab).toHaveBeenCalledTimes(1)

    act(() => (close as () => void)())
    expect(fixture.viewer.closeComposeTab).toHaveBeenCalledTimes(1)
  })

  it('routes the top-bar panel button through the shared close path', async () => {
    renderWorkspace()
    await waitFor(() => expect(fixture.composerProps).not.toBeNull())

    act(() => (fixture.composerProps?.onOpenComposeTab as () => void)())
    expect(fixture.viewer.openComposeTab).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: 'Activity' }))
    // Closing the panel must close the Compose tab too, or the inline
    // composer keeps showing its summary after the panel is gone.
    expect(fixture.viewer.closeComposeTab).toHaveBeenCalledTimes(1)
  })

  it('marks the transcript busy while streaming and announces when the reply ends', async () => {
    applyState({
      sessionId: 's1',
      messages: [{ id: 1, role: 'user', content: 'Hello', parentMessageId: null } as MessageItem],
      isStreaming: true,
    })
    const view = renderWorkspace()
    const scroll = document.querySelector('[data-chat-scroll-root]')
    expect(scroll).toHaveAttribute('aria-busy', 'true')
    const live = document.querySelector('[aria-live="polite"].sr-only')
    expect(live).toHaveTextContent('Generating…')

    applyState({ isStreaming: false })
    view.rerender(<ChatWorkspace />)
    await waitFor(() => expect(live).toHaveTextContent('Reply complete'))
    expect(scroll).not.toHaveAttribute('aria-busy')
  })

  it('the course chip follows the route, and is locked while the adapter still holds the previous conversation', async () => {
    fixture.routeSessionId = 'chat-b'
    applyState({ sessionId: 'chat-a' })
    const view = renderWorkspace()
    expect(fixture.chipProps).toMatchObject({ sessionId: 'chat-b', disabled: true })

    applyState({ sessionId: 'chat-b' })
    view.rerender(<ChatWorkspace />)
    await waitFor(() => expect(fixture.chipProps).toMatchObject({ sessionId: 'chat-b', disabled: false }))
    // Leaving the course clears the conversation's course path for its next turn.
    ;(fixture.chipProps?.onRemoved as (id: string) => void)('chat-b')
    expect(fixture.adapter.setMasteryPathId).toHaveBeenCalledWith(null)
  })

  /**
   * A turn paused on an ask_user question (learning or normal mode: the
   * one chat page sends both). What the user types is their answer; if the
   * turn that asked is gone, the text is sent as a new message rather than
   * dropped — the composer has already cleared the box (#1273).
   */
  const askUserMessage = (): MessageItem => ({
    id: 1,
    role: 'assistant',
    content: '',
    parentMessageId: null,
    events: [
      {
        type: 'tool_result',
        metadata: {
          tool_call_id: 'call-1',
          tool_metadata: { ask_user: { questions: [{ id: 'q', prompt: 'Which one?' }] } },
        },
      } as unknown as StreamEvent,
    ],
  } as MessageItem)

  it('a reply to an open question goes to the question when the turn accepts it', async () => {
    applyState({ sessionId: 's-ask', messages: [askUserMessage()] })
    fixture.adapter.submitUserReply.mockResolvedValueOnce(true)
    renderWorkspace()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    })
    expect(fixture.adapter.submitUserReply).toHaveBeenCalledWith({ text: 'Explain photosynthesis' })
    expect(fixture.adapter.sendMessage).not.toHaveBeenCalled()
  })

  it('a refused reply is sent as a new message, keeping what was typed', async () => {
    applyState({ sessionId: 's-ask', messages: [askUserMessage()] })
    fixture.adapter.submitUserReply.mockResolvedValueOnce(false)
    renderWorkspace()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    })
    expect(fixture.adapter.submitUserReply).toHaveBeenCalledWith({ text: 'Explain photosynthesis' })
    await waitFor(() => expect(fixture.adapter.sendMessage).toHaveBeenCalled())
    expect(fixture.adapter.sendMessage.mock.calls[0][0]).toBe('Explain photosynthesis')
  })

  /** Another version waits for an answer; the one on screen is finished. */
  const otherVersionAsks = (isStreaming: boolean): Partial<ChatState> => ({
    sessionId: 's-1',
    messages: [
      { id: 1, role: 'user', content: 'Q', parentMessageId: null },
      { id: 2, role: 'assistant', content: 'A', parentMessageId: 1 },
      { id: 3, role: 'user', content: 'Q again', parentMessageId: null },
      { ...askUserMessage(), id: 4, parentMessageId: 3 },
    ],
    selectedBranches: { null: 1 },
    isStreaming,
    isOtherVersionRunning: true,
  })

  it.each([true, false])('asks a new question below the version on screen (%s)', async isStreaming => {
    applyState(otherVersionAsks(isStreaming))
    renderWorkspace()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    })
    expect(fixture.adapter.submitUserReply).not.toHaveBeenCalled()
    expect(fixture.adapter.queueMessage).not.toHaveBeenCalled()
    expect(fixture.adapter.sendMessage.mock.calls[0][0]).toBe('Explain photosynthesis')
    expect(fixture.listProps).toMatchObject({ isStreaming: false, isConversationBusy: true })
  })

  it('a retried turn names the message it replaces, and the send after it does not', async () => {
    applyState({
      sessionId: 's-1',
      messages: [
        { id: 3, role: 'user', content: 'Q2', parentMessageId: 2 },
        { id: 4, role: 'assistant', content: 'A2', parentMessageId: 3 },
      ],
    })
    renderWorkspace()
    const send = () => fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(fixture.listProps?.onRetryTurn).toBeTypeOf('function'))
    act(() => fixture.listProps!.onRetryTurn!(fixture.listProps!.messages[0]))

    await act(async () => send())
    await waitFor(() => expect(fixture.adapter.sendMessage).toHaveBeenCalledTimes(1))
    expect(fixture.adapter.sendMessage.mock.calls[0][4]).toEqual({
      parentMessageId: 2,
      editedMessageId: 3,
    })

    await act(async () => send())
    await waitFor(() => expect(fixture.adapter.sendMessage).toHaveBeenCalledTimes(2))
    expect(fixture.adapter.sendMessage.mock.calls[1][4]).toEqual({})
  })

  it('resumes a saved conversation whose capability is no longer registered as chat', async () => {
    fixture.routeSessionId = 'old-chat'
    applyState({ sessionId: 'old-chat', activeCapability: 'removed-capability', isStreaming: true })
    const view = renderWorkspace()
    expect(fixture.adapter.setCapability).not.toHaveBeenCalled()

    applyState({ isStreaming: false })
    view.rerender(<ChatWorkspace />)
    await waitFor(() => expect(fixture.adapter.setCapability).toHaveBeenCalledWith(null))
  })

  it('renders the empty draft home and bootstraps a new session', async () => {
    const view = renderWorkspace()

    // The draft session is created once on mount (no session id in the URL).
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalledTimes(1))
    expect(fixture.adapter.newSession).toHaveBeenCalledWith({
      workspaceId: null,
    })

    // Empty home: the Gradus wordmark, idle composer; no DeepTutor mark.
    const heading = screen.getByRole('heading', { level: 1 })
    expect(heading).toHaveAccessibleName('Gradus')
    expect(fixture.composerProps?.gradus).toMatchObject({ mode: 'normal' })
    // The empty home has no starter row.
    expect(screen.queryByTestId('starter-suggestions')).toBeNull()
    expect(screen.getByTestId('composer')).toHaveAttribute('data-streaming', 'false')
    expect(screen.queryByTestId('message-list')).toBeNull()

    // Header affordances exist; the conversation's own menu (save, export,
    // organize) waits for there to be a conversation.
    expect(screen.getByRole('button', { name: 'Conversation actions' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Activity' })).toBeEnabled()

    // The active session is published to the app shell for the sidebar.
    expect(fixture.setActiveSessionId).toHaveBeenCalledWith(null)

    // A first send goes through the adapter's sendMessage.
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    })
    expect(fixture.adapter.sendMessage).toHaveBeenCalledWith(
      'Explain photosynthesis',
      [],
      expect.objectContaining({ _resource_reuse: expect.any(Object) }),
      [],
      {},
      [],
      undefined
    )
    view.unmount()
  })

  it('walks the streaming turn: sent → streaming → done', async () => {
    const view = renderWorkspace()
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalled())

    // The adapter applies the optimistic user row once the turn starts.
    applyState({
      sessionId: 's-1',
      isStreaming: true,
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis' },
        { id: 2, role: 'assistant', content: '', events: [] },
      ],
    })
    view.rerender(<ChatWorkspace />)

    expect(screen.getByTestId('message-list')).toHaveAttribute('data-streaming', 'true')
    expect(
      within(screen.getByTestId('message-list')).getByText('Explain photosynthesis')
    ).toBeInTheDocument()
    expect(screen.getByTestId('composer')).toHaveAttribute('data-streaming', 'true')

    // Stream deltas land on the assistant row's event log.
    applyState({
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis' },
        {
          id: 2,
          role: 'assistant',
          content: 'Plants convert',
          events: [streamEvent('content', 'Plants convert')],
        },
      ],
    })
    view.rerender(<ChatWorkspace />)
    expect(
      within(screen.getByTestId('message-list')).getByText('Plants convert')
    ).toBeInTheDocument()
    expect(fixture.listProps?.messages[1].events).toHaveLength(1)

    // The turn settles: streaming flags drop on both surfaces.
    applyState({
      isStreaming: false,
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis' },
        {
          id: 2,
          role: 'assistant',
          content: 'Plants convert sunlight into sugar.',
          events: [
            streamEvent('content', 'Plants convert'),
            streamEvent('done', '', { metadata: { status: 'completed' } }),
          ],
        },
      ],
    })
    view.rerender(<ChatWorkspace />)
    expect(screen.getByTestId('message-list')).toHaveAttribute('data-streaming', 'false')
    expect(screen.getByTestId('composer')).toHaveAttribute('data-streaming', 'false')
    // No error banner while the turn is healthy.
    expect(screen.queryByRole('alert')).toBeNull()
    view.unmount()
  })

  it('shows the submission-failure banner and resends from it', async () => {
    const view = renderWorkspace()
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalled())

    applyState({
      sessionId: 's-1',
      submissionFailed: true,
      lastTurnFailed: true,
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis' },
        {
          id: 2,
          role: 'user',
          content: 'Hello offline',
          failedSubmission: true,
        },
      ],
    })
    view.rerender(<ChatWorkspace />)

    const banner = screen.getByRole('alert')
    expect(banner).toHaveAttribute('data-submission-error', 'true')
    expect(banner).toHaveTextContent(
      'This message was not sent. Please send it again.'
    )
    // The unsent row renders as part of the transcript, marked by its flag.
    expect(fixture.listProps?.messages.at(-1)?.failedSubmission).toBe(true)

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Resend' }))
    })
    expect(fixture.adapter.resendLastMessage).toHaveBeenCalledTimes(1)

    // The degraded variant (recovered text, lost context) explains itself
    // and offers no resend that would drop the missing context.
    applyState({ submissionNeedsReview: true })
    view.rerender(<ChatWorkspace />)
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Message text was saved, but its attachments or settings could not be restored. Copy it and send again.'
    )
    expect(screen.queryByRole('button', { name: 'Resend' })).toBeNull()
    view.unmount()
  })

  it('surfaces a retryable failure when the URL session cannot be loaded', async () => {
    fixture.routeSessionId = 's-404'
    fixture.adapter.loadSession.mockRejectedValue(new Error('gone'))
    const view = renderWorkspace()

    // Loading overlay first, then the terminal, retryable failure state.
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(fixture.adapter.loadSession).toHaveBeenCalledWith(
      's-404',
      expect.objectContaining({ revalidate: false })
    )

    fixture.adapter.loadSession.mockResolvedValue([])
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    })
    await waitFor(() => expect(fixture.adapter.loadSession).toHaveBeenCalledTimes(2))
    view.unmount()
  })

  it('clears an open side chat when its thread is detached from a message', async () => {
    const view = renderWorkspace()
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalled())

    applyState({
      sessionId: 's-1',
      messages: [{ id: 1, role: 'user', content: 'Explain photosynthesis' }],
    })
    view.rerender(<ChatWorkspace />)
    await waitFor(() => expect(fixture.listProps?.onDetachThread).toBeTypeOf('function'))

    const thread = {
      id: 'thread-1',
      session_id: 'thread-1',
      title: 'Why fork returns twice',
      created_at: 1,
      updated_at: 1,
      message_count: 2,
      last_message: '',
      preferences: { tutor_source_message_id: 7 },
    } satisfies SessionSummary

    await act(async () => {
      await fixture.listProps!.onDetachThread!(thread)
    })

    expect(updateSessionOrganization).toHaveBeenCalledWith(
      'thread-1',
      { tutor_source_message_id: null },
      undefined
    )
    // The tab must forget the anchor too, or its next send would file the
    // thread back under the message the learner just detached.
    expect(fixture.viewer.clearSideChatSource).toHaveBeenCalledWith('thread-1', 7)
    view.unmount()
  })

  it('clears deleted-source tabs after deleting a turn', async () => {
    const view = renderWorkspace()
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalled())

    fixture.adapter.deleteTurn.mockResolvedValue({
      detachedThreadIds: ['thread-1'],
      deletedMessageIds: [1],
    })
    applyState({
      sessionId: 's-1',
      messages: [{ id: 1, role: 'user', content: 'Explain photosynthesis' }],
    })
    view.rerender(<ChatWorkspace />)
    await waitFor(() => expect(fixture.listProps?.onDeleteTurn).toBeTypeOf('function'))

    await act(async () => {
      await fixture.listProps!.onDeleteTurn!(1)
    })

    expect(fixture.adapter.deleteTurn).toHaveBeenCalledWith(1)
    // The open tab only forgets the deleted message's anchor; a newer pending
    // selection is preserved by the id comparison inside the panel.
    expect(fixture.viewer.clearSideChatSource).toHaveBeenCalledWith('thread-1', 1)
    view.unmount()
  })
})

describe('ReaderTabBridge web citations', () => {
  it('declines the URL while the viewer panel has not mounted', () => {
    const onOpenPanel = vi.fn()
    let controller: ReaderTabController | null = null

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: null }}
          onOpenPanel={onOpenPanel}
        />
        <ReaderTabControllerProbe
          onReady={(next) => {
            controller = next
          }}
        />
      </ReaderTabProvider>
    )

    expect(controller).not.toBeNull()
    // False keeps the citation link's own destination, so the browser opens
    // the source instead of a panel that has no tab to put it in.
    expect(controller!.openWeb('https://example.com/paper')).toBe(false)
    expect(onOpenPanel).not.toHaveBeenCalled()
  })

  it('opens a web source in the panel on a narrow screen', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(max-width: 767px)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
    const onOpenPanel = vi.fn()
    const panel = { openWebTab: vi.fn(), openReaderTab: vi.fn() }
    let controller: ReaderTabController | null = null

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: panel as never }}
          onOpenPanel={onOpenPanel}
        />
        <ReaderTabControllerProbe
          onReady={(next) => {
            controller = next
          }}
        />
      </ReaderTabProvider>
    )

    // The panel covers the conversation on a phone, so the web tab still
    // opens there instead of leaving the chat for the browser.
    expect(controller!.openWeb('https://example.com/paper')).toBe(true)
    expect(onOpenPanel).toHaveBeenCalledTimes(1)
    expect(panel.openWebTab).toHaveBeenCalledWith('https://example.com/paper')
  })

  it('navigates to the full-screen reader on a narrow screen', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(max-width: 767px)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    const onOpenPanel = vi.fn()
    const panel = { openWebTab: vi.fn(), openReaderTab: vi.fn() }
    let controller: ReaderTabController | null = null
    const target = {
      bookId: encodeReaderBookId('math kb', 'unit/source.pdf'),
      pageId: '12',
      citedPageId: '13',
      label: 'source.pdf',
    }

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: panel as never }}
          onOpenPanel={onOpenPanel}
        />
        <ReaderTabControllerProbe
          onReady={(next) => {
            controller = next
          }}
        />
      </ReaderTabProvider>
    )

    act(() => controller!.open(target))
    // A 440px side column has nowhere to sit on a phone: the click goes to
    // the reader's own route, and no panel is opened.
    expect(assign).toHaveBeenCalledWith(
      readerPageRoute(target.bookId, '13')
    )
    expect(onOpenPanel).not.toHaveBeenCalled()
    expect(panel.openReaderTab).not.toHaveBeenCalled()
  })
})

/**
 * Clicks a link and reports whether its default survived. The window listener
 * runs after the renderer's handler, and stops jsdom from actually navigating.
 */
function clickAndKeepDefault(link: HTMLElement): boolean {
  let prevented = true
  const stopNavigation = (event: Event) => {
    prevented = (event as MouseEvent).defaultPrevented
    event.preventDefault()
  }
  window.addEventListener('click', stopNavigation)
  try {
    fireEvent.click(link)
  } finally {
    window.removeEventListener('click', stopNavigation)
  }
  return !prevented
}

describe('ReaderTabBridge book citations', () => {
  // A wide screen is the default; the phone-width cases above stub their own
  // media query, so state this one explicitly.
  beforeEach(() => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
  })

  const target = {
    bookId: encodeReaderBookId('math kb', 'unit/source.pdf'),
    pageId: '12',
    citedPageId: '12',
    label: 'source.pdf',
  }
  const sourceEvents = [
    {
      type: 'sources',
      stage: 'responding',
      metadata: {
        sources: [
          {
            type: 'rag',
            kb_name: 'math kb',
            document_key: 'unit/source.pdf',
            page: 12,
            file_name: 'source.pdf',
          },
        ],
      },
    },
  ] as never

  it('leaves the click to the full reader route while the panel is not mounted', async () => {
    const onOpenPanel = vi.fn()

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: null }}
          onOpenPanel={onOpenPanel}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={sourceEvents}
        />
      </ReaderTabProvider>
    )

    const link = await screen.findByRole('link', { name: '1' })
    expect(link).toHaveAttribute(
      'href',
      readerPageRoute(target.bookId, '12')
    )
    // Nothing opened a side tab, so the marker's own reader route survives.
    expect(clickAndKeepDefault(link)).toBe(true)
    expect(onOpenPanel).not.toHaveBeenCalled()
  })

  it('opens the side reader tab and keeps the conversation in place', async () => {
    const onOpenPanel = vi.fn()
    const panel = { openReaderTab: vi.fn(), openWebTab: vi.fn() }

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: panel as never }}
          onOpenPanel={onOpenPanel}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={sourceEvents}
        />
      </ReaderTabProvider>
    )

    const link = await screen.findByRole('link', { name: '1' })
    // The side tab took the click: the browser must not also navigate.
    expect(clickAndKeepDefault(link)).toBe(false)
    expect(panel.openReaderTab).toHaveBeenCalledWith(target)
    expect(onOpenPanel).toHaveBeenCalledTimes(1)
  })
})
