// Modified by the Gradus project, 2026.
import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LearningNavigation } from '@/components/sidebar/LearningNavigation'
import { initI18n } from '@/i18n/init'
import { invalidateClientCache } from '@/core/client-cache'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'

vi.mock('next/navigation', () => ({ usePathname: () => '/learning', useSearchParams: () => new URLSearchParams() }))

initI18n('en')

const mastery = { topics: [] as unknown[] }

beforeEach(() => {
  localStorage.clear()
  invalidateClientCache('navigation:')
  mastery.topics = []
  stubFetch((req) => {
    if (req.pathname === '/api/dashboard/learning-index' && req.method === 'GET') {
      return jsonResponse({
        sources: { mastery: mastery.topics },
        failed: [],
      })
    }
    return undefined
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

it('leads with a new learning conversation row that opens the chat page in learning mode', async () => {
  render(<LearningNavigation />)
  const link = await screen.findByRole('link', { name: 'New learning conversation' })
  expect(link).toHaveAttribute('href', '/chat?mode=learning')
  const links = screen.getAllByRole('link')
  expect(links[0]).toBe(link)
  expect(links[1]).toHaveAttribute('href', '/learning/new')
})


it('files a conversation under the record it was held in', async () => {
  mastery.topics = [{
    path_id: 'p1', name: 'Vectors', updated_at: 50, content_workspace_id: '', reviews: [],
    metadata: { status: 'active', goal: 'Vectors', created_at: 10 },
    map: { counts: { total: 2, mastered: 1 } },
  }]
  const session = (id: string, title: string, updated: number, pathId = '') => ({
    session_id: id, title, created_at: updated, updated_at: updated, content_workspace_id: '',
    preferences: pathId ? { workspace_mode: 'mastery_path' as const, mastery_path_id: pathId } : { workspace_mode: 'mastery_path' as const, mastery_path_id: 'gone' },
  })
  const rows = [session('s1', 'Dot products', 990, 'p1'), session('s2', 'Old path chat', 20)]
  render(<LearningNavigation sessions={{
    rows: rows as never,
    activeSessionId: null,
    render: list => <ul>{list.map(row => <li key={row.session_id}>{row.title}</li>)}</ul>,
  }} />)
  await screen.findByText('Vectors')
  const region = within(screen.getByRole('region', { name: 'Your learning' }))
  // The path takes the time of its latest conversation and leads the list.
  expect(region.getAllByRole('link')[0]).toHaveTextContent('Vectors')
  expect(region.queryByText('Dot products')).toBeNull()
  // A conversation whose path is gone stands on its own.
  expect(region.getByText('Old path chat')).toBeInTheDocument()
  fireEvent.click(region.getByRole('button', { name: 'Show 1 conversations' }))
  expect(region.getByText('Dot products')).toBeInTheDocument()
  // Searching for a conversation finds it inside its record.
  fireEvent.click(region.getByRole('button', { name: 'Hide 1 conversations' }))
  fireEvent.click(screen.getByRole('button', { name: 'Search your learning' }))
  fireEvent.change(screen.getByRole('searchbox', { name: 'Search your learning' }), { target: { value: 'dot' } })
  expect(region.getByText('Dot products')).toBeInTheDocument()
  expect(region.queryByText('Old path chat')).toBeNull()
})
