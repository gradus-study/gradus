// Modified by the Gradus project, 2026.
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import OrganizedSessionList from '@/components/sessions/OrganizedSessionList'
import type { SessionSummary } from '@/lib/session-api'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }) }))
afterEach(cleanup)

const session: SessionSummary = {
  id: 'chat-1',
  session_id: 'chat-1',
  title: 'Learning algebra',
  created_at: 1,
  updated_at: 1,
  message_count: 1,
  last_message: '',
  preferences: { workspace_id: 'algebra' },
}

function show() {
  render(
    <OrganizedSessionList
      sessions={[session]}
      activeSessionId="chat-1"
      onSelect={vi.fn()}
      onRename={vi.fn()}
      onDelete={vi.fn()}
      onOrganize={vi.fn()}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: 'Conversation actions' }))
}

it('does not expose a workspace move from a conversation row', () => {
  show()
  expect(screen.queryByRole('menuitem', { name: 'Move to workspace' })).toBeNull()
  expect(screen.queryByRole('menuitem', { name: 'General workspace' })).toBeNull()
  expect(screen.queryByRole('menuitem', { name: 'Algebra' })).toBeNull()
})
