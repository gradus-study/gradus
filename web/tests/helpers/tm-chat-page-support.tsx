// MIT-licensed project file (not derived from DeepTutor sources).
/** Course, session, and persona responses and the screen size for the Gradus chat page tests. */
import { vi } from 'vitest'

import { initI18n } from '@/i18n/init'
import { invalidateClientCache } from '@/core/client-cache'
import { type Course, type CourseSessionView } from '@/lib/course-api'
import { invalidatePersonasCache } from '@/lib/personas-api'
import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'
import { jsonResponse, stubFetch, type RecordedFetch } from '@/tests/helpers/boundary'

initI18n('en')

export const state = {
  push: vi.fn(),
  replace: vi.fn(),
  mobile: false,
  courses: [] as Course[],
  views: {} as Record<string, CourseSessionView>,
  personas: [] as Array<{ name: string; description: string; source: string; read_only: boolean }>,
  onCourseSession: null as ((sessionId: string) => Response | Promise<Response>) | null,
  onUnbind: null as ((sessionId: string) => Response | Promise<Response>) | null,
  sessions: [] as Array<Record<string, unknown>>,
  searchResults: [] as Array<Record<string, unknown>>,
}

// Dynamic matchMedia stub installed before `useDevice` caches its MediaQueryLists.
const mediaListeners = new Set<() => void>()
Object.defineProperty(window, 'matchMedia', {
  configurable: true,
  writable: true,
  value: (query: string) =>
    ({
      get matches() {
        return query.includes('max-width') ? state.mobile : !state.mobile
      },
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: (_type: string, listener: () => void) => mediaListeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => mediaListeners.delete(listener),
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList,
})

export function setMobile(next: boolean) {
  state.mobile = next
  mediaListeners.forEach((listener) => listener())
}

export const course = (course_id: string, name: string, extra: Partial<Course> = {}): Course => ({
  course_id,
  discipline: 'math',
  discipline_sub: '',
  canonical_name: name,
  aliases: [],
  path_id: `p_${course_id}`,
  path_status: 'final',
  kind: 'multi_book',
  books: [],
  status: 'active',
  origin: 'user_create',
  revision: 1,
  created_at: 0,
  updated_at: 0,
  outline_prompted_at: null,
  ...extra,
})
export const binding = (session_id: string, course_id: string, bindingState: 'bound' | 'pending' | 'declined' = 'bound') => ({
  binding_id: `b_${session_id}`, session_id, course_id, state: bindingState, source: 'jev_auto', confirmed: false,
  origin_turn_id: 't1', created_at: 0, resolved_at: null, ended_at: null,
})
export const view = (sessionId: string, courseId: string | null, bindingState: 'bound' | 'pending' | 'declined' = 'bound', proposals: CourseSessionView['proposals'] = []): CourseSessionView => ({
  binding: courseId ? binding(sessionId, courseId, bindingState) : null,
  course: courseId ? state.courses.find(item => item.course_id === courseId) ?? null : null,
  proposals,
})

export const noop = () => {}
export const plus = { onAttach: noop, onHistory: noop, onQuestionBank: noop }

export let recorded: RecordedFetch[] = []

class StubSocket extends EventTarget {
  static OPEN = 1
  readyState = 1
  send() {}
  close() {}
}

export function resetTmChatPage() {
  initI18n('en')
  window.history.replaceState(null, '', '/chat')
  invalidateClientCache('')
  invalidatePersonasCache()
  updateRecoveryPrincipal({ enabled: false, authenticated: true })
  state.push.mockReset()
  state.replace.mockReset()
  setMobile(false)
  state.courses = []
  state.views = {}
  state.personas = []
  state.onCourseSession = null
  state.onUnbind = null
  state.sessions = []
  state.searchResults = []

  vi.stubGlobal('WebSocket', StubSocket)

  const stub = stubFetch(async (request) => {
    if (request.pathname === '/api/courses' && request.method === 'GET') {
      return jsonResponse({ courses: state.courses })
    }
    const unbindMatch = /^\/api\/courses\/sessions\/([^/]+)\/unbind$/.exec(request.pathname)
    if (unbindMatch && request.method === 'POST') {
      const sessionId = decodeURIComponent(unbindMatch[1])
      if (state.onUnbind) return state.onUnbind(sessionId)
      return jsonResponse({ unbound: true, previous_course_id: 'c1', binding: null })
    }
    const courseSessionMatch = /^\/api\/courses\/sessions\/([^/]+)$/.exec(request.pathname)
    if (courseSessionMatch) {
      const sessionId = decodeURIComponent(courseSessionMatch[1])
      if (request.method === 'GET') {
        if (state.onCourseSession) return state.onCourseSession(sessionId)
        return jsonResponse(state.views[sessionId] ?? { binding: null, course: null, proposals: [] })
      }
      if (request.method === 'PUT') {
        return jsonResponse({
          binding: binding(sessionId, (request.json() as { course_id: string }).course_id),
          backfilled_rows: 0,
          mastery_rows_left_on_previous_path: 0,
        })
      }
    }
    if (request.pathname === '/api/personas' && request.method === 'GET') {
      return jsonResponse({ personas: state.personas })
    }
    if (request.pathname === '/api/sessions' && request.method === 'GET') {
      return jsonResponse({ sessions: state.sessions })
    }
    if (request.pathname === '/api/sessions/search' && request.method === 'GET') {
      return jsonResponse({
        sessions: state.searchResults,
        total: state.searchResults.length,
        limit: Number(request.searchParams.get('limit') ?? 50),
        offset: Number(request.searchParams.get('offset') ?? 0),
      })
    }
    if (request.pathname === '/api/sessions/s1' && request.method === 'GET') {
      return jsonResponse({
        id: 's1',
        session_id: 's1',
        title: 'Limits',
        created_at: 1,
        updated_at: 1,
        status: 'completed',
        messages: [],
        preferences: { mastery_path_id: 'p_c1', workspace_mode: 'mastery_path', capability: 'tm_mastery' },
      })
    }
    if (request.pathname === '/api/sessions/capabilities') {
      return jsonResponse({ submission_replacement: false })
    }
    if (request.pathname === '/api/question-notebook/materials') {
      return jsonResponse([])
    }
    if (request.pathname === '/api/question-notebook/entries') {
      const isCorrect = request.searchParams.get('is_correct')
      const items =
        isCorrect === 'false'
          ? []
          : [
              {
                id: 7,
                question: '求极限 lim (1−cos x)/x²',
                session_title: '',
                is_correct: true,
                difficulty: '',
                bookmarked: false,
                user_answer: '',
                material_title: '高等数学',
                section_title: '第1章',
              },
            ]
      return jsonResponse({ items, total: items.length })
    }
    if (request.pathname === '/api/capabilities/registered') {
      return jsonResponse({ capabilities: [{ id: 'chat', available: true }] })
    }
    if (request.pathname === '/api/dashboard/learning-index') {
      return jsonResponse({ sources: { mastery: [], practice: [] }, failed: [] })
    }
    return undefined
  })
  recorded = stub.calls
}

export function cleanupTmChatPage() {
  vi.unstubAllGlobals()
}

export const courseListCalls = () => recorded.filter((c) => c.pathname === '/api/courses' && c.method === 'GET')
export const courseSessionGetCalls = () =>
  recorded.filter((c) => /^\/api\/courses\/sessions\/[^/]+$/.test(c.pathname) && c.method === 'GET')
export const putBindingCalls = () =>
  recorded.filter((c) => /^\/api\/courses\/sessions\/[^/]+$/.test(c.pathname) && c.method === 'PUT')
export const unbindCalls = () =>
  recorded.filter((c) => /^\/api\/courses\/sessions\/[^/]+\/unbind$/.test(c.pathname) && c.method === 'POST')
export const personaListCalls = () => recorded.filter((c) => c.pathname === '/api/personas' && c.method === 'GET')
