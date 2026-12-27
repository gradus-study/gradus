// Modified by the Gradus project, 2026.

// Shared workspace rendering and HTTP fixtures drive transcript, composer, navigation and citation scenarios.
import { fixture } from "./chat-workspace-smoke-mocks";

import { act, fireEvent, render, screen } from '@testing-library/react';
import { useEffect } from 'react';
import { vi } from 'vitest';

import {
  useReaderTabOpener,
  type ReaderTabController
} from '@/context/ReaderTabContext';
import type { ChatState } from '@/features/chat/ChatStateAdapter';
import type { StreamEvent } from '@/features/chat/model/protocol';
import { initI18n } from '@/i18n/init';
import { invalidateClientCache } from '@/lib/client-cache';
import { invalidateEnabledOptionalToolsCache } from '@/lib/tools-settings';
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from '@/tests/helpers/boundary';
import { replaceComposerText } from '../../helpers/composer-editor';

initI18n('en')

/**
 * Smoke coverage for the chat home surface.
 *
 * Mounts the real ChatWorkspace (with real composer, message list, and course
 * chip) over a controlled ChatStateAdapter boundary and fetch-level HTTP
 * stubs, while `next/dynamic` keeps lazy viewer/picker chunks out of the run.
 */



export const { default: ChatWorkspace, ReaderTabBridge } = await import(
  '@/features/chat/components/ChatWorkspace'
)

export function ReaderTabControllerProbe({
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

export function emptyChatState(): ChatState {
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

export function streamEvent(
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

export function WorkspaceTree() {
  return (
    <AppShellTestProvider
      value={{ setActiveSessionId: fixture.setActiveSessionId, language: 'en' }}
    >
      <ChatWorkspace />
    </AppShellTestProvider>
  )
}

export function renderWorkspace() {
  return render(<WorkspaceTree />)
}

/** Move the mocked adapter to its next state the way its provider would. */
export function applyState(patch: Partial<ChatState>) {
  fixture.adapter.state = { ...fixture.adapter.state, ...patch }
}

/** Let the page's choice of libraries reach the state, as the conversation store does. */
export function writeToFixture() {
  fixture.adapter.setKBs.mockImplementation((knowledgeBases: string[]) => applyState({ knowledgeBases }))
  fixture.adapter.configureSession.mockImplementation((patch: Partial<ChatState>, key: string) => {
    if (key === fixture.adapter.state.sessionKey) applyState(patch)
  })
}

export async function sendFromComposer(content = 'Explain photosynthesis') {
  const textbox = screen.getByRole('textbox')
  await act(async () => {
    replaceComposerText(textbox, content)
    fireEvent.keyDown(textbox, { key: 'Enter' })
  })
}

export const attachmentNames = () =>
  screen
    .queryAllByRole('button', { name: /^Remove / })
    .map(button => button.getAttribute('aria-label')!.replace(/^Remove /, ''))

export const pasteFiles = (...names: string[]) => {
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

export class StubUploadRequest {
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

export const calcCourse = {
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

export let recorded: RecordedFetch[] = []


export function setupSmoke() {
  vi.clearAllMocks()
  invalidateClientCache('')
  invalidateEnabledOptionalToolsCache()
  URL.createObjectURL ??= () => 'blob:test'
  URL.revokeObjectURL ??= () => undefined
  fixture.routeSessionId = null
  fixture.adapter.state = emptyChatState()
  fixture.onKnowledgeList = null
  fixture.onKnowledgeCheck = null
  fixture.onToolsFetch = null
  fixture.sessionThreads = []
  fixture.coursesEnabled = false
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
      if (fixture.onKnowledgeList) return fixture.onKnowledgeList()
      return jsonResponse([])
    }
    if (
      request.pathname.startsWith('/api/knowledge-bases/') &&
      request.pathname !== '/api/knowledge-bases/supported-file-types'
    ) {
      const ref = decodeURIComponent(request.pathname.slice('/api/knowledge-bases/'.length))
      if (fixture.onKnowledgeCheck) return fixture.onKnowledgeCheck(ref)
      return jsonResponse({ name: ref }, 200)
    }
    if (request.pathname === '/api/tools') {
      if (fixture.onToolsFetch) return fixture.onToolsFetch()
      return jsonResponse({ enabled_optional_tools: [], tools: [] })
    }
    if (request.pathname === '/api/courses') {
      return jsonResponse({ courses: fixture.coursesEnabled ? [calcCourse] : [] })
    }
    const unbindMatch = /^\/api\/courses\/sessions\/([^/]+)\/unbind$/.exec(request.pathname)
    if (unbindMatch && request.method === 'POST') {
      return jsonResponse({ unbound: true, previous_course_id: 'c_calc', binding: null })
    }
    const courseSessionMatch = /^\/api\/courses\/sessions\/([^/]+)$/.exec(request.pathname)
    if (courseSessionMatch && request.method === 'GET') {
      const sid = decodeURIComponent(courseSessionMatch[1])
      return jsonResponse(
        fixture.coursesEnabled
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
      return jsonResponse({ threads: fixture.sessionThreads })
    }
    const orgMatch = /^\/api\/sessions\/([^/]+)\/organization$/.exec(request.pathname)
    if (orgMatch) {
      const sid = decodeURIComponent(orgMatch[1])
      return jsonResponse({ session: { session_id: sid, title: '', preferences: {} } })
    }
    return undefined
  })
  recorded = stub.calls
}

export function cleanupSmoke() {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
}
