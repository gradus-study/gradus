// Modified by the Gradus project, 2026.
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { UserMessage } from '@/features/chat/messages/ChatMessageList'
import { initI18n } from '@/i18n/init'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'

initI18n('en')
beforeEach(() => {
  // The server lists one connected subagent; everything else answers empty.
  stubFetch(request =>
    request.pathname === '/api/subagents/connections'
      ? jsonResponse({ connections: [{ name: 'Codex', agent_kind: 'codex' }] })
      : undefined,
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('keeps the subagent selection visible in the same reference tree', async () => {
  render(<UserMessage index={0} msg={{
    role: 'user', content: 'Check this', requestSnapshot: {
      content: 'Check this', enabledTools: [], knowledgeBases: ['Codex'], language: 'en',
    },
  }} />)
  expect(await screen.findByText('Ask subagent')).toBeVisible()
  expect(screen.getByText('Codex')).toBeVisible()
})

it('does not add consultation references to an ordinary message', () => {
  render(<UserMessage index={0} msg={{ role: 'user', content: 'Hello' }} />)
  expect(screen.queryByText('Ask subagent')).toBeNull()
})
