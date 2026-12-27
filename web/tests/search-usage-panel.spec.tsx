// MIT-licensed project file (not derived from DeepTutor sources).
import React from 'react'
import { render, screen } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { SearchUsagePanel } from '@/components/settings/SearchUsagePanel'

const mock = vi.hoisted(() => ({ fetch: vi.fn() }))
vi.mock('@/core/http/client', () => ({ apiUrl: (s: string) => s, apiFetch: (...args: unknown[]) => mock.fetch(...args) }))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (s: string, o?: { count: number }) => (o ? `${s}=${o.count}` : s) }),
}))
beforeEach(() => mock.fetch.mockReset())

it('shows the state, the searches and the use of each provider', async () => {
  mock.fetch.mockResolvedValue({
    ok: true,
    json: async () => ({
      month: '2026-12',
      providers: [
        { provider: 'exa', state: 'ready', requests: 32, used: 0.128, limit: 9.5, unit: 'usd' },
        { provider: 'tavily', state: 'quota_used', requests: 990, used: 990, limit: 990, unit: 'credits' },
      ],
    }),
  })
  render(<SearchUsagePanel />)
  const [exa, tavily] = await screen.findAllByRole('listitem')
  expect(mock.fetch).toHaveBeenCalledWith('/api/settings/search-usage')
  expect(exa.textContent).toContain('settings.searchUsage.state.ready')
  expect(exa.textContent).toContain('settings.searchUsage.requests=32')
  expect(exa.textContent).toContain('$0.13 / $9.50')
  expect(tavily.textContent).toContain('settings.searchUsage.state.quota_used')
  expect(tavily.textContent).toContain('990 / 990')
})

it('says so when the use cannot be read', async () => {
  mock.fetch.mockResolvedValue({ ok: false })
  render(<SearchUsagePanel />)
  expect((await screen.findByRole('alert')).textContent).toBe('settings.searchUsage.error')
})
