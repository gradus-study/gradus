// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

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
import { invalidateClientCache } from '@/lib/client-cache'
import { readerPageRoute } from '@/lib/learning-routes'
import { encodeReaderBookId } from '@/lib/reader'
import type { SessionSummary } from '@/lib/session-api'
import * as photoUpload from '@/core/composer/photos'
import { invalidateEnabledOptionalToolsCache } from '@/lib/tools-settings'
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from '@/tests/helpers/boundary'
import { replaceComposerText } from '../helpers/composer-editor'

initI18n('en')

/**
 * Smoke coverage for the chat home surface.
 *
 * Mounts the real ChatWorkspace (with real composer, message list, and course
 * chip) over a controlled ChatStateAdapter boundary and fetch-level HTTP
 * stubs, while `next/dynamic` keeps lazy viewer/picker chunks out of the run.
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

vi.mock('next/navigation', async importOriginal => {
  const actual = await importOriginal<typeof import('next/navigation')>()
  return {
    ...actual,
    useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
    usePathname: () => (fixture.routeSessionId ? `/chat/${fixture.routeSessionId}` : '/chat'),
    useSearchParams: () => new URLSearchParams(''),
  }
})

vi.mock('next/dynamic', async () => {
  const { forwardRef, useImperativeHandle } = await import('react')
  return {
    default: (loader: () => Promise<unknown>) => {
      if (String(loader).includes('SessionViewerPanel')) {
        return forwardRef(function StubViewer(_props: unknown, ref) {
          useImperativeHandle(ref, () => fixture.viewer as never, [])
          return null
        })
      }
      return () => null
    },
  }
})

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

function WorkspaceTree() {
  return (
    <AppShellTestProvider
      value={{ setActiveSessionId: fixture.setActiveSessionId, language: 'en' }}
    >
      <ChatWorkspace />
    </AppShellTestProvider>
  )
}

function renderWorkspace() {
  return render(<WorkspaceTree />)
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

async function sendFromComposer(content = 'Explain photosynthesis') {
  const textbox = screen.getByRole('textbox')
  await act(async () => {
    replaceComposerText(textbox, content)
    fireEvent.keyDown(textbox, { key: 'Enter' })
  })
}

const attachmentNames = () =>
  screen
    .queryAllByRole('button', { name: /^Remove / })
    .map(button => button.getAttribute('aria-label')!.replace(/^Remove /, ''))

const pasteFiles = (...names: string[]) => {
  const textbox = screen.getByRole('textbox')
  const event = new Event('paste', { bubbles: true, cancelable: true })
  Object.defineProperty(event, 'clipboardData', {
    value: {
      items: names.map(name => ({
        kind: 'file',
        getAsFile: () => new File(['x'], name, { type: 'image/jpeg' }),
      })),
    },
  })
  fireEvent(textbox, event)
}

class StubUploadRequest {
  upload: { onprogress?: (event: { loaded: number }) => void } = {}
  onload?: () => void
  onloadend?: () => void
  status = 0
  response: unknown = null
  filename = ''
  open(_method: string, url: string) {
    const parsed = new URL(url, 'http://localhost')
    this.filename = parsed.searchParams.get('filename') ?? 'file'
  }
  setRequestHeader() {}
  send() {
    queueMicrotask(() => {
      this.status = 201
      this.response = {
        upload_id: `u-${this.filename}`,
        filename: this.filename,
        mime_type: 'image/jpeg',
        size_bytes: 1,
        expires_at: Date.now() / 1000 + 3600,
      }
      this.onload?.()
      this.onloadend?.()
    })
  }
  abort() {}
}

const calcCourse = {
  course_id: 'c_calc',
  discipline: 'math',
  discipline_sub: '',
  canonical_name: 'Calculus',
  aliases: [],
  path_id: 'p_calc',
  path_status: 'final',
  kind: 'multi_book',
  books: [],
  status: 'active',
  origin: 'user_create',
  revision: 1,
  created_at: 0,
  updated_at: 0,
  outline_prompted_at: null,
}

let recorded: RecordedFetch[] = []
let onKnowledgeList: (() => Response | Promise<Response>) | null = null
let onKnowledgeCheck: ((ref: string) => Response | Promise<Response>) | null = null
let onToolsFetch: (() => Response | Promise<Response>) | null = null
let sessionThreads: SessionSummary[] = []
let coursesEnabled = false

describe('ChatWorkspace smoke', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    invalidateClientCache('')
    invalidateEnabledOptionalToolsCache()
    URL.createObjectURL ??= () => 'blob:test'
    URL.revokeObjectURL ??= () => undefined
    fixture.routeSessionId = null
    fixture.adapter.state = emptyChatState()
    onKnowledgeList = null
    onKnowledgeCheck = null
    onToolsFetch = null
    sessionThreads = []
    coursesEnabled = false
    vi.stubGlobal('XMLHttpRequest', StubUploadRequest)

    const stub = stubFetch(async (request) => {
      if (request.pathname === '/api/capabilities/registered') {
        return jsonResponse({ capabilities: [{ id: 'chat', available: true }] })
      }
      if (request.pathname === '/api/settings/workspace/registrations') {
        return jsonResponse({ workspaces: [] })
      }
      if (request.pathname === '/api/settings/workspace/resources') {
        return jsonResponse({ skills: [], mcp: [], knowledge_bases: [] })
      }
      if (request.pathname === '/api/settings/llm-options') {
        return jsonResponse({ options: [], active: null })
      }
      if (request.pathname === '/api/subagents/settings') {
        return jsonResponse({ consult_budget: 3, backends: {} })
      }
      if (request.pathname === '/api/knowledge-bases/list') {
        if (onKnowledgeList) return onKnowledgeList()
        return jsonResponse([])
      }
      if (
        request.pathname.startsWith('/api/knowledge-bases/') &&
        request.pathname !== '/api/knowledge-bases/supported-file-types'
      ) {
        const ref = decodeURIComponent(request.pathname.slice('/api/knowledge-bases/'.length))
        if (onKnowledgeCheck) return onKnowledgeCheck(ref)
        return jsonResponse({ name: ref }, 200)
      }
      if (request.pathname === '/api/tools') {
        if (onToolsFetch) return onToolsFetch()
        return jsonResponse({ enabled_optional_tools: [], tools: [] })
      }
      if (request.pathname === '/api/courses') {
        return jsonResponse({ courses: coursesEnabled ? [calcCourse] : [] })
      }
      const unbindMatch = /^\/api\/courses\/sessions\/([^/]+)\/unbind$/.exec(request.pathname)
      if (unbindMatch && request.method === 'POST') {
        return jsonResponse({ unbound: true, previous_course_id: 'c_calc', binding: null })
      }
      const courseSessionMatch = /^\/api\/courses\/sessions\/([^/]+)$/.exec(request.pathname)
      if (courseSessionMatch && request.method === 'GET') {
        const sid = decodeURIComponent(courseSessionMatch[1])
        return jsonResponse(
          coursesEnabled
            ? {
                binding: {
                  binding_id: 'b1',
                  session_id: sid,
                  course_id: 'c_calc',
                  state: 'bound',
                  source: 'jev_auto',
                  confirmed: true,
                  origin_turn_id: 't1',
                  created_at: 0,
                  resolved_at: 0,
                  ended_at: null,
                },
                course: calcCourse,
                proposals: [],
              }
            : { binding: null, course: null, proposals: [] },
        )
      }
      const threadsMatch = /^\/api\/sessions\/([^/]+)\/threads$/.exec(request.pathname)
      if (threadsMatch && request.method === 'GET') {
        return jsonResponse({ threads: sessionThreads })
      }
      const orgMatch = /^\/api\/sessions\/([^/]+)\/organization$/.exec(request.pathname)
      if (orgMatch) {
        const sid = decodeURIComponent(orgMatch[1])
        return jsonResponse({ session: { session_id: sid, title: '', preferences: {} } })
      }
      return undefined
    })
    recorded = stub.calls
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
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
    const preparing = () => document.querySelector('[data-keep-page="true"]') !== null

    applyState({ sessionKey: 'a', sessionId: 'a' })
    fixture.routeSessionId = 'a'
    const view = renderWorkspace()
    await act(async () => {})
    await act(async () => pasteFiles('a1.jpg', 'a2.jpg'))
    expect(preparing()).toBe(true)

    applyState({ sessionKey: 'b', sessionId: 'b' })
    fixture.routeSessionId = 'b'
    await act(async () => view.rerender(<WorkspaceTree />))
    expect(preparing()).toBe(false)

    // The old work ends while the new conversation prepares a photo of its own.
    await act(async () => pasteFiles('b1.jpg'))
    await act(async () => pending[0].finish())
    expect(pending.map(item => item.name)).toEqual(['a1.jpg', 'b1.jpg', 'a2.jpg'])
    expect(preparing()).toBe(true)
    await act(async () => pending[2].finish())
    expect(preparing()).toBe(true)
    await act(async () => pending[1].finish())
    await waitFor(() => expect(attachmentNames()).toEqual(['b1.jpg']))
  })

  it('keeps the libraries and tools it has when asking again fails', async () => {
    onKnowledgeList = () => jsonResponse([{ name: 'calculus' }])
    onToolsFetch = () => jsonResponse({ enabled_optional_tools: ['reason'], tools: [] })
    applyState({ sessionId: 's1', knowledgeBases: ['calculus'] })
    const view = renderWorkspace()
    await waitFor(() => expect(fixture.adapter.setTools).toHaveBeenCalledWith(['reason']))
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
    expect(screen.getByRole('menuitemcheckbox', { name: 'calculus' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))

    applyState({ enabledTools: ['reason'] })
    view.rerender(<WorkspaceTree />)

    const toolsBefore = recorded.filter(c => c.pathname === '/api/tools').length
    onKnowledgeList = () => Promise.reject(new Error('busy'))
    onToolsFetch = () => Promise.reject(new Error('busy'))
    await act(async () => void window.dispatchEvent(new Event('focus')))
    await waitFor(() =>
      expect(recorded.filter(c => c.pathname === '/api/tools').length).toBeGreaterThan(toolsBefore),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
    expect(screen.getByRole('menuitemcheckbox', { name: 'calculus' })).toBeInTheDocument()
    expect(fixture.adapter.setTools.mock.lastCall?.[0]).toEqual(['reason'])
    expect(fixture.adapter.setKBs).not.toHaveBeenCalled()
  })

  it.each([
    ['cannot say', false, ['calculus', 'account:u-2:kb:Notes']],
    ['says that it is gone', true, ['calculus']],
  ])('with a library of another account missing from the list, the server %s', async (_, gone, kept) => {
    const checkedRefs: string[] = []
    onKnowledgeList = () => jsonResponse([{ name: 'calculus' }])
    onKnowledgeCheck = (ref) => {
      checkedRefs.push(ref)
      return jsonResponse({}, gone ? 404 : 200)
    }
    writeToFixture()
    applyState({ sessionId: 's1', knowledgeBases: ['calculus', 'deleted', 'account:u-2:kb:Notes'] })
    const { rerender } = renderWorkspace()
    await act(async () => {})
    await act(async () => rerender(<WorkspaceTree />))
    await act(async () => rerender(<WorkspaceTree />))
    expect(fixture.adapter.state.knowledgeBases).toEqual(kept)
    expect(checkedRefs).toContain('account:u-2:kb:Notes')
    expect(checkedRefs).not.toContain('deleted')
  })

  it('leaves the conversation alone that was opened before the server answered', async () => {
    let answer!: (gone: boolean) => void
    onKnowledgeList = () => jsonResponse([{ name: 'calculus' }])
    onKnowledgeCheck = () =>
      new Promise<Response>(resolve => {
        answer = (gone) => resolve(jsonResponse({}, gone ? 404 : 200))
      })
    writeToFixture()
    applyState({ sessionKey: 'a', sessionId: 'a', knowledgeBases: ['calculus', 'account:u-2:kb:Notes'] })
    renderWorkspace()
    await waitFor(() => expect(answer).toBeTypeOf('function'))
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
    const rowOf = () => {
      const scroll = document.querySelector('[data-chat-scroll-root]') as HTMLElement
      return within(scroll).getByText('Why?').closest('[data-chat-message-id]')
    }
    const draftRow = rowOf()
    expect(draftRow).not.toBeNull()

    applyState({ sessionKey: 's1', sessionId: 's1', boundFromKey: 'draft' })
    await act(async () => rerender(<WorkspaceTree />))
    expect(rowOf()).toBe(draftRow)

    applyState({ sessionKey: 's2', sessionId: 's2', boundFromKey: null })
    await act(async () => rerender(<WorkspaceTree />))
    expect(rowOf()).not.toBe(draftRow)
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
    const expand = await screen.findByRole('button', { name: 'Expand editor' })

    await act(async () => {
      fireEvent.click(expand)
    })
    expect(fixture.viewer.openComposeTab).toHaveBeenCalledTimes(1)
  })

  it('routes the top-bar panel button through the shared close path', async () => {
    renderWorkspace()
    const expand = await screen.findByRole('button', { name: 'Expand editor' })

    await act(async () => {
      fireEvent.click(expand)
    })
    expect(fixture.viewer.openComposeTab).toHaveBeenCalledTimes(1)

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Activity' }))
    })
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
    view.rerender(<WorkspaceTree />)
    await waitFor(() => expect(live).toHaveTextContent('Reply complete'))
    expect(scroll).not.toHaveAttribute('aria-busy')
  })

  it('the course chip follows the route, and is locked while the adapter still holds the previous conversation', async () => {
    coursesEnabled = true
    fixture.routeSessionId = 'chat-b'
    applyState({ sessionId: 'chat-a' })
    const view = renderWorkspace()
    const lockedChip = await screen.findByRole('button', { name: 'Course: Calculus' })
    expect(lockedChip).toBeDisabled()

    applyState({ sessionId: 'chat-b' })
    view.rerender(<WorkspaceTree />)
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Course: Calculus' })).toBeEnabled(),
    )
    // Leaving the course clears the conversation's course path for its next turn.
    fireEvent.click(screen.getByRole('button', { name: 'Course: Calculus' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'Remove from course' }))
    })
    expect(fixture.adapter.setMasteryPathId).toHaveBeenCalledWith(null)
  })

  /**
   * A turn paused on an ask_user question (learning or normal mode: the
   * one chat page sends both). What the user types is their answer; if the
   * turn that asked is gone, the text is sent as a new message rather than
   * dropped — the composer has already cleared the box.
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
    await sendFromComposer()
    expect(fixture.adapter.submitUserReply).toHaveBeenCalledWith({ text: 'Explain photosynthesis' })
    expect(fixture.adapter.sendMessage).not.toHaveBeenCalled()
  })

  it('a refused reply is sent as a new message, keeping what was typed', async () => {
    applyState({ sessionId: 's-ask', messages: [askUserMessage()] })
    fixture.adapter.submitUserReply.mockResolvedValueOnce(false)
    renderWorkspace()
    await sendFromComposer()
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
    await sendFromComposer()
    expect(fixture.adapter.submitUserReply).not.toHaveBeenCalled()
    expect(fixture.adapter.queueMessage).not.toHaveBeenCalled()
    expect(fixture.adapter.sendMessage.mock.calls[0][0]).toBe('Explain photosynthesis')
    // While another version runs, the version on screen cannot be deleted.
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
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
    const retry = await screen.findByRole('button', { name: 'Retry' })
    fireEvent.click(retry)

    await sendFromComposer()
    await waitFor(() => expect(fixture.adapter.sendMessage).toHaveBeenCalledTimes(1))
    expect(fixture.adapter.sendMessage.mock.calls[0][4]).toEqual({
      parentMessageId: 2,
      editedMessageId: 3,
    })

    await sendFromComposer()
    await waitFor(() => expect(fixture.adapter.sendMessage).toHaveBeenCalledTimes(2))
    expect(fixture.adapter.sendMessage.mock.calls[1][4]).toEqual({})
  })

  it('resumes a saved conversation whose capability is no longer registered as chat', async () => {
    fixture.routeSessionId = 'old-chat'
    applyState({ sessionId: 'old-chat', activeCapability: 'removed-capability', isStreaming: true })
    const view = renderWorkspace()
    expect(fixture.adapter.setCapability).not.toHaveBeenCalled()

    applyState({ isStreaming: false })
    view.rerender(<WorkspaceTree />)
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
    expect(screen.getByRole('button', { name: 'Chat mode: Normal mode' })).toBeInTheDocument()
    // The empty home has no starter row and no message transcript yet.
    expect(screen.queryByTestId('starter-suggestions')).toBeNull()
    expect(document.querySelector('[data-chat-scroll-root]')).toBeNull()

    // Header affordances exist; the conversation's own menu (save, export,
    // organize) waits for there to be a conversation.
    expect(screen.getByRole('button', { name: 'Conversation actions' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Activity' })).toBeEnabled()

    // The active session is published to the app shell for the sidebar.
    expect(fixture.setActiveSessionId).toHaveBeenCalledWith(null)

    // A first send goes through the adapter's sendMessage.
    await sendFromComposer()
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
        { id: 1, role: 'user', content: 'Explain photosynthesis', parentMessageId: null },
        { id: 2, role: 'assistant', content: '', parentMessageId: 1, events: [] },
      ],
    })
    await act(async () => view.rerender(<WorkspaceTree />))

    expect(document.querySelector('[data-chat-scroll-root]')).toHaveAttribute('aria-busy', 'true')
    const scroll = document.querySelector('[data-chat-scroll-root]') as HTMLElement
    expect(within(scroll).getByText('Explain photosynthesis')).toBeInTheDocument()

    // Stream deltas land on the assistant row's event log.
    applyState({
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis', parentMessageId: null },
        {
          id: 2,
          role: 'assistant',
          content: 'Plants convert',
          parentMessageId: 1,
          events: [streamEvent('content', 'Plants convert')],
        },
      ],
    })
    await act(async () => view.rerender(<WorkspaceTree />))
    expect(await within(scroll).findByText('Plants convert')).toBeInTheDocument()

    // The turn settles: streaming flags drop on both surfaces.
    applyState({
      isStreaming: false,
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis', parentMessageId: null },
        {
          id: 2,
          role: 'assistant',
          content: 'Plants convert sunlight into sugar.',
          parentMessageId: 1,
          events: [
            streamEvent('content', 'Plants convert'),
            streamEvent('done', '', { metadata: { status: 'completed' } }),
          ],
        },
      ],
    })
    await act(async () => view.rerender(<WorkspaceTree />))
    expect(document.querySelector('[data-chat-scroll-root]')).not.toHaveAttribute('aria-busy')
    expect(await within(scroll).findByText('Plants convert sunlight into sugar.')).toBeInTheDocument()
    // No error banner while the turn is healthy.
    expect(screen.queryByRole('alert')).toBeNull()
    await act(async () => {})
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
        { id: 1, role: 'user', content: 'Explain photosynthesis', parentMessageId: null },
        {
          id: 2,
          role: 'user',
          content: 'Hello offline',
          parentMessageId: 1,
          failedSubmission: true,
        },
      ],
    })
    await act(async () => view.rerender(<WorkspaceTree />))

    const banner = screen.getByRole('alert')
    expect(banner).toHaveAttribute('data-submission-error', 'true')
    expect(banner).toHaveTextContent(
      'This message was not sent. Please send it again.'
    )
    expect(screen.getByText('Hello offline')).toBeInTheDocument()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Resend' }))
    })
    expect(fixture.adapter.resendLastMessage).toHaveBeenCalledTimes(1)

    // The degraded variant (recovered text, lost context) explains itself
    // and offers no resend that would drop the missing context.
    applyState({ submissionNeedsReview: true })
    view.rerender(<WorkspaceTree />)
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Message text was saved, but its attachments or settings could not be restored. Copy it and send again.'
    )
    expect(screen.queryByRole('button', { name: 'Resend' })).toBeNull()
    await act(async () => {})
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
    sessionThreads = [
      {
        id: 'thread-1',
        session_id: 'thread-1',
        title: 'Why fork returns twice',
        created_at: 1,
        updated_at: 1,
        message_count: 2,
        last_message: '',
        preferences: { tutor_source_message_id: 7 },
      },
    ]
    applyState({
      sessionId: 's-1',
      messages: [
        { id: 7, role: 'user', content: 'Explain photosynthesis' },
      ],
    })
    const view = renderWorkspace()

    const marker = await screen.findByRole('button', { name: 'Tutor threads on this message' })
    fireEvent.click(marker)
    const detach = await screen.findByRole('button', { name: 'Detach from this message' })
    await act(async () => {
      fireEvent.click(detach)
    })

    const patchCall = recorded.find(
      c => c.pathname === '/api/sessions/thread-1/organization' && c.method === 'PATCH',
    )
    expect(patchCall).toBeDefined()
    expect(patchCall!.json()).toEqual({ tutor_source_message_id: null })
    // The tab must forget the anchor too, or its next send would file the
    // thread back under the message the learner just detached.
    expect(fixture.viewer.clearSideChatSource).toHaveBeenCalledWith('thread-1', 7)
    view.unmount()
  })

  it('clears deleted-source tabs after deleting a turn', async () => {
    fixture.adapter.deleteTurn.mockResolvedValue({
      detachedThreadIds: ['thread-1'],
      deletedMessageIds: [1],
    })
    applyState({
      sessionId: 's-1',
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis' },
        { id: 2, role: 'assistant', content: 'Plants convert sunlight.', parentMessageId: 1 },
      ],
    })
    const view = renderWorkspace()

    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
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
