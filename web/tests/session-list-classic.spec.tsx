// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import SessionList from '@/components/SessionList'
import type { SessionSummary } from '@/lib/session-api'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }) }))
const NOW = new Date('2026-12-29T09:00:00Z')
beforeEach(() => { vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(NOW) })
afterEach(() => { cleanup(); vi.useRealTimers() })

const row = (id: string, title: string, updated_at: number): SessionSummary => ({
  id, session_id: id, title, created_at: updated_at, updated_at, message_count: 1, last_message: '', preferences: {},
})

it('lists conversations in one flat list, without day groups, and opens the one clicked', () => {
  const onSelect = vi.fn()
  const now = NOW.getTime() / 1000
  render(
    <SessionList
      sessions={[row('today', 'Fourier series', now), row('old', 'Laplace transform', now - 30 * 86400)]}
      activeSessionId="today"
      onSelect={onSelect}
      onRename={vi.fn()}
      onDelete={vi.fn()}
    />,
  )
  const titles = screen.getAllByText(/Fourier series|Laplace transform/).map((item) => item.textContent)
  expect(titles).toEqual(['Fourier series', 'Laplace transform'])
  expect(screen.queryByText('Today')).toBeNull()
  expect(screen.queryByText('Earlier')).toBeNull()
  fireEvent.click(screen.getByText('Laplace transform'))
  expect(onSelect).toHaveBeenCalledWith('old')
})
