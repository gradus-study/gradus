// Modified by the Gradus project, 2026.
import { act, renderHook, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { hydrateTopicSource, useTopicSourceLibrary } from '@/hooks/useTopicSourceLibrary'
import { apiFetch } from '@/core/http/client'

vi.mock('@/core/http/client', () => ({ apiFetch: vi.fn() }))
vi.mock('@/lib/api', () => ({ apiUrl: (path: string) => path }))
const translate = (key: string) => key

it('reads the current workspace indexes and pins file expansion to their source', async () => {
  window.history.replaceState({}, '', '/learning/mastery?dt_workspace=destination')
  const origin = { content_workspace_id: 'original', content_workspace_name: 'Original' }
  vi.mocked(apiFetch).mockImplementation(async url => {
    const path = new URL(String(url), 'http://localhost').pathname
    const data = path.endsWith('/files')
      ? { files: [{ name: 'lesson.pdf', type: 'file' }] }
      : {
          items: path.endsWith('/knowledge')
            ? [{ id: 'workspace:original:kb:notes', name: 'notes', ...origin }]
            : [],
          unavailable_workspaces: [],
        }
    return new Response(JSON.stringify(data), { status: 200 })
  })
  const { result } = renderHook(() => useTopicSourceLibrary(translate))
  await waitFor(() => expect(result.current.loading).toBe(false))
  const kb = result.current.library.knowledgeBases[0]
  await act(() => result.current.loadChildren(kb))
  expect(result.current.childLists[kb.key].error).toBe('')
  expect(result.current.childLists[kb.key].candidates[0]).toMatchObject({
    sourceId: 'lesson.pdf',
    content_workspace_id: 'original',
  })
  const urls = vi
    .mocked(apiFetch)
    .mock.calls.map(call => new URL(String(call[0]), 'http://localhost'))
  expect(urls.some(url => url.pathname.endsWith('/notebooks'))).toBe(false)
  expect(
    urls
      .filter(url => url.pathname.includes('source-library'))
      .every(url => url.searchParams.get('dt_workspace') === 'destination')
  ).toBe(true)
  expect(
    urls
      .filter(url => /\/files$/.test(url.pathname))
      .every(url => url.searchParams.get('dt_workspace') === 'original')
  ).toBe(true)
  expect(window.location.search).toBe('?dt_workspace=destination')
})
