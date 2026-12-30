// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import SkillsSection from '@/components/space/SkillsSection'
import { invalidateClientCache } from '@/core/client-cache'
import { initI18n } from '@/i18n/init'
import { listSkills } from '@/lib/skills-api'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'

initI18n('en')

beforeEach(() => {
  invalidateClientCache('')
  window.history.replaceState({}, '', '/space/skills')
})
afterEach(() => vi.unstubAllGlobals())

it('normalizes the account skill list and reuses it until a forced refresh', async () => {
  const { calls } = stubFetch(() =>
    jsonResponse({
      skills: [
        {
          name: 'review',
          description: 'Review a solution',
          tags: [' Math ', 'math', '', 'Logic'],
          source: 'builtin',
          read_only: true,
        },
        { name: 'outline', tags: null, source: 'legacy' },
      ],
    })
  )
  const expected = [
    {
      name: 'review',
      description: 'Review a solution',
      tags: ['math', 'logic'],
      source: 'builtin',
      read_only: true,
    },
    { name: 'outline', description: '', tags: [], source: 'user', read_only: false },
  ]
  expect(await listSkills()).toEqual(expected)
  expect(await listSkills()).toEqual(expected)
  expect(calls).toHaveLength(1)
  expect(await listSkills({ force: true })).toEqual(expected)
  expect(calls).toHaveLength(2)
  for (const call of calls) {
    expect(call.method).toBe('GET')
    expect(call.pathname).toBe('/api/skills/list')
    expect(call.searchParams.toString()).toBe('')
    expect(call.headers.has('X-DeepTutor-Workspace')).toBe(false)
  }
})

it.each([false, true])(
  'skill deletion with confirmation %s preserves or removes the account skill',
  async confirmed => {
    let deleted = false
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(confirmed)
    const { calls } = stubFetch(request => {
      if (request.pathname === '/api/skills/list')
        return jsonResponse({
          skills: deleted ? [] : [{ name: 'review', description: 'Review a solution', tags: [] }],
        })
      if (request.pathname === '/api/skills/tags/list') return jsonResponse({ tags: [] })
      if (request.pathname === '/api/settings/workspace/resource-usage')
        return jsonResponse({ workspaces: [] })
      if (request.pathname === '/api/skills/review' && request.method === 'DELETE') {
        deleted = true
        return jsonResponse({ deleted: true })
      }
      throw new Error(`Unexpected request: ${request.method} ${request.url}`)
    })
    render(<SkillsSection />)
    expect(await screen.findByText('review')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(confirm).toHaveBeenCalledWith('Delete skill "review"?'))
    await waitFor(() => {
      if (confirmed) expect(screen.queryByText('review')).not.toBeInTheDocument()
      else expect(screen.getByRole('button', { name: 'Delete' })).toBeEnabled()
    })
    expect(deleted).toBe(confirmed)
    expect(calls.filter(call => call.method === 'DELETE')).toHaveLength(confirmed ? 1 : 0)
    expect(await listSkills()).toEqual(
      confirmed
        ? []
        : [
            {
              name: 'review',
              description: 'Review a solution',
              tags: [],
              source: 'user',
              read_only: false,
            },
          ]
    )
    const usage = calls.find(call => call.pathname.endsWith('/resource-usage'))!
    expect(Object.fromEntries(usage.searchParams)).toEqual({
      kind: 'skills',
      resource_id: 'review',
    })
    for (const call of calls) {
      expect(call.searchParams.has('dt_workspace')).toBe(false)
      expect(call.headers.has('X-DeepTutor-Workspace')).toBe(false)
    }
  }
)
