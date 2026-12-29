// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import SessionList from '@/components/SessionList'
import type { SessionSummary } from '@/lib/session-api'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }) }))
afterEach(cleanup)

const row = (id: string, title: string, updated_at: number): SessionSummary => ({
  id, session_id: id, title, created_at: updated_at, updated_at, message_count: 1, last_message: '', preferences: {},
})

it('lists conversations in one flat list, without day groups, and opens the one clicked', () => {
  const onSelect = vi.fn()
  const now = Date.now() / 1000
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
