// MIT-licensed project file (not derived from DeepTutor sources).
// Sidebar navigation, viewport state and synthetic conversation data.
import { vi } from 'vitest'
import type { CourseMap } from '@/lib/course-map-api'
import type { SessionSummary } from '@/lib/session-api'

const state = vi.hoisted(() => ({
  collapsed: false,
  mobile: false,
  admin: false,
  map: { courses: [], sessions: {} } as CourseMap,
  mapFails: false,
  pathname: '/chat',
  push: vi.fn(),
  setCollapsed: vi.fn(),
}))

export { state }

const mediaListeners = new Set<() => void>()
Object.defineProperty(window, 'matchMedia', {
  configurable: true,
  value: (query: string) => ({
    get matches() {
      if (query.includes('max-width')) return state.mobile
      if (query.includes('min-width')) return !state.mobile
      return false
    },
    media: query,
    onchange: null,
    addListener: (fn: () => void) => mediaListeners.add(fn),
    removeListener: (fn: () => void) => mediaListeners.delete(fn),
    addEventListener: (_event: string, fn: () => void) => mediaListeners.add(fn),
    removeEventListener: (_event: string, fn: () => void) => mediaListeners.delete(fn),
    dispatchEvent: () => false,
  }),
})

export function setMobileViewport(next: boolean) {
  state.mobile = next
  for (const listener of mediaListeners) listener()
}

export const navigationMock = {
  usePathname: () => state.pathname,
  useRouter: () => ({ push: state.push, replace: vi.fn() }),
}
export const dynamicMock = { default: () => () => null }

export const NOW = new Date(2026, 10, 15, 12, 0, 0)
export const seconds = (date: Date) => date.getTime() / 1000

export function chat(id: string, title: string, daysAgo: number, preferences: SessionSummary['preferences'] = {}): SessionSummary {
  const at = seconds(NOW) - daysAgo * 86_400
  return { id, session_id: id, title, created_at: at, updated_at: at, message_count: 2, last_message: '', preferences }
}

export const course = (course_id: string, name: string, extra: Partial<CourseMap['courses'][number]> = {}) => ({
  course_id,
  name,
  discipline: 'math',
  path_id: `p_${course_id}`,
  path_status: 'final',
  status: 'active',
  updated_at: seconds(NOW) - 30 * 86_400,
  ...extra,
})

export const filed = (course_id: string) => ({ course_id, path_id: `p_${course_id}`, folder_id: null })
