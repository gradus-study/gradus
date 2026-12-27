// MIT-licensed project file (not derived from DeepTutor sources).
/** Learning sidebar state, locked notices, and the chat command palette. */
import { act, fireEvent, render, screen } from '@testing-library/react'
import i18next from 'i18next'
import { MessageCircle } from 'lucide-react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { LockedFeatureNotice } from '@/components/access/RequireCapability'
import { CommandPalette } from '@/components/sidebar/CommandPalette'
import { ensureLanguage } from '@/i18n/init'
import {
  cleanupTmChatPage,
  noop,
  resetTmChatPage,
  state,
} from '@/tests/helpers/tm-chat-page-support'

vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ push: state.push, replace: state.replace }),
}))

beforeEach(resetTmChatPage)
afterEach(cleanupTmChatPage)

describe('sidebar entry on a learning conversation', () => {
  it('"My learning" is current on the learning pages, not in a learning conversation (on /chat)', async () => {
    const { isEntryActive } = await import('@/features/ui-layout/tm/shell-entries')
    expect(isEntryActive('/learning', '/learning')).toBe(true)
    expect(isEntryActive('/learning/mastery', '/learning')).toBe(true)
    expect(isEntryActive('/learning/mastery/p1', '/learning')).toBe(true)
    expect(isEntryActive('/chat', '/learning')).toBe(false)
    expect(isEntryActive('/chat/s1', '/learning')).toBe(false)
  })
})

describe('locked notice', () => {
  it('reads one whole translated sentence (no untranslated model phrase)', async () => {
    await ensureLanguage('zh')
    await i18next.changeLanguage('zh')
    const view = render(<LockedFeatureNotice capability="llm" />)
    try {
      expect(screen.getByText('你的账户还没有分配对话模型，请联系管理员开通。')).toBeInTheDocument()
      expect(document.body.textContent).not.toMatch(/LLM/)
    } finally {
      view.unmount()
      await i18next.changeLanguage('en')
    }
  })
})

describe('command palette', () => {
  it('leaves out the /space resource pages when the shell does not offer them', async () => {
    Element.prototype.scrollIntoView = () => {}
    const categories = [{ id: 'learning', label: 'My learning', icon: MessageCircle, href: '/learning' }]
    const palette = (resources?: boolean) => (
      <CommandPalette
        open
        onClose={noop}
        categories={categories}
        sessions={[]}
        onNewChat={noop}
        {...(resources === undefined ? {} : { resources })}
      />
    )
    const { rerender } = render(palette())
    await act(async () => {})
    // The MCP page's row reads "MCP Services" / "MCP 服务" (whichever i18n is loaded).
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'mcp' } })
    expect(screen.getByText(/MCP/)).toBeInTheDocument()
    rerender(palette(false))
    expect(screen.queryByText(/MCP/)).toBeNull()
  })
})
