// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { initI18n } from '@/i18n/init'
import { PathTitle } from '@/components/space/learning/PathTitle'
import { stubFetch, jsonResponse } from '@/tests/helpers/boundary'

vi.mock('next/navigation', () => ({
  useParams: () => ({ pathId: 'path-1' }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

import MasteryTopicPage from '@/app/(workspace)/learning/mastery/[pathId]/page'

initI18n('en')
afterEach(() => vi.unstubAllGlobals())

const topic = {
  path_id: 'path-1',
  path_revision: 1,
  name: 'Calculus',
  sources: [],
  next: {
    action: 'learn',
    knowledge_point_id: 'kp-1',
    knowledge_point_name: 'Limits',
    knowledge_point_type: 'concept',
    status: 'new',
    gate: '',
    mastery: 0,
    threshold: 1,
    reason: 'Continue learning',
    forgetting_risk: 0,
    pending_prompt: '',
    session_id: '',
  },
  map: {
    complete: false,
    modules: [],
    counts: { mastered: 0, learning: 0, new: 0, total: 0 },
  },
  metadata: { description: '', goal: '' },
}

describe('PathTitle', () => {
  it('seeds the editor with storedName rather than the derived displayName', () => {
    const onRename = vi.fn(async () => {})
    render(<PathTitle displayName="Derived Module Title" storedName="" onRename={onRename} />)

    expect(screen.getByRole('heading', { name: 'Derived Module Title' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    const input = screen.getByRole('textbox', {
      name: 'Topic name',
    }) as HTMLInputElement
    expect(input.value).toBe('')
  })

  it('does not commit dirty edits on blur, and commits when Enter is pressed', async () => {
    const onRename = vi.fn(async () => {})
    render(<PathTitle displayName="Calculus" storedName="Calculus" onRename={onRename} />)

    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    const input = screen.getByRole('textbox', { name: 'Topic name' })
    fireEvent.change(input, { target: { value: 'Real Analysis' } })
    fireEvent.blur(input)

    expect(onRename).not.toHaveBeenCalled()
    expect(screen.getByRole('textbox', { name: 'Topic name' })).toBeInTheDocument()

    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(onRename).toHaveBeenCalledWith('Real Analysis'))
    await waitFor(() =>
      expect(screen.queryByRole('textbox', { name: 'Topic name' })).toBeNull(),
    )
  })
})

describe('mastery topic page', () => {
  it('shows the course name and renames it from the page', async () => {
    const fetcher = stubFetch(request => {
      if (request.pathname.endsWith('/events')) return jsonResponse({ events: [] })
      if (request.pathname.endsWith('/sessions')) {
        return jsonResponse({ path_id: 'path-1', sessions: [] })
      }
      if (request.pathname.endsWith('/review-strategies')) {
        return jsonResponse({ strategies: [] })
      }
      if (request.method === 'PATCH') {
        expect(request.pathname).toBe('/api/mastery-paths/progress/path-1')
        expect(request.json()).toEqual({ name: 'Linear Algebra' })
        return jsonResponse({ status: 'ok', name: 'Linear Algebra' })
      }
      if (request.pathname === '/api/mastery-paths/topics/path-1') {
        return jsonResponse(topic)
      }
      return undefined
    })

    render(<MasteryTopicPage />)
    expect(await screen.findByRole('heading', { name: 'Calculus' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    const input = screen.getByRole('textbox', { name: 'Topic name' })
    fireEvent.change(input, { target: { value: 'Linear Algebra' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    expect(await screen.findByRole('heading', { name: 'Linear Algebra' })).toBeInTheDocument()
    expect(fetcher.calls.some(call => call.method === 'PATCH')).toBe(true)
  })
})
