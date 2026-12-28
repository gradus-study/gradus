// MIT-licensed project file (not derived from DeepTutor sources).
import { expect, it, vi } from 'vitest'
import { fetchCourseMap } from '@/lib/course-map-api'

const respond = vi.hoisted(() => ({ status: 200, body: {} as unknown }))
vi.mock('@/core/http/client', () => ({
  apiUrl: (path: string) => path,
  apiFetch: vi.fn(async () => new Response(JSON.stringify(respond.body), { status: respond.status })),
}))


it('reads courses and conversations', async () => {
  respond.status = 200
  respond.body = { courses: [{ course_id: 'c1' }], sessions: { s1: { course_id: 'c1', path_id: 'p', folder_id: null } } }
  const map = await fetchCourseMap()
  expect(map.courses).toHaveLength(1)
  expect(map.sessions.s1.course_id).toBe('c1')
})

it('treats a refusal (no course access) as no courses', async () => {
  respond.status = 403
  respond.body = { detail: 'forbidden' }
  expect(await fetchCourseMap()).toEqual({ courses: [], sessions: {} })
})

it('reports other failures', async () => {
  respond.status = 503
  await expect(fetchCourseMap()).rejects.toThrow('503')
})
