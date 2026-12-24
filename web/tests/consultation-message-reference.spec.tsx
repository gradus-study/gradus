// Modified by the Gradus project, 2026.
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { UserMessage } from '@/features/chat/messages/ChatMessageList'
import { initI18n } from '@/i18n/init'

initI18n('en')
vi.mock('@/hooks/useConnectedAgentKinds', () => ({ useConnectedAgentKinds: () => ({ Codex: 'codex' }) }))
afterEach(cleanup)

it('keeps the subagent selection visible in the same reference tree', () => {
  render(<UserMessage index={0} msg={{
    role: 'user', content: 'Check this', requestSnapshot: {
      content: 'Check this', enabledTools: [], knowledgeBases: ['Codex'], language: 'en',
    },
  }} />)
  expect(screen.getByText('Ask subagent')).toBeVisible()
  expect(screen.getByText('Codex')).toBeVisible()
})

it('does not add consultation references to an ordinary message', () => {
  render(<UserMessage index={0} msg={{ role: 'user', content: 'Hello' }} />)
  expect(screen.queryByText('Ask subagent')).toBeNull()
})
