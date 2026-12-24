// Modified by the Gradus project, 2026.
import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import AnswerModeMenu, { AgentLinkMenu } from '@/components/chat/home/AnswerModeMenu'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))
vi.mock('@/lib/personas-api', () => ({ listPersonas: async () => [] }))
vi.mock('next/link', () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}))


it('hands the turn to a connected agent, and takes it back', () => {
  const onChange = vi.fn()
  const view = render(
    <AnswerModeMenu
      placement="down"
      answerers={{ value: null, onChange, agents: [{ name: 'Claude Code', kind: 'claude_code' }] }}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: /Preferences/ }))
  fireEvent.click(screen.getByRole('option', { name: /Claude Code/ }))
  expect(onChange).toHaveBeenLastCalledWith('subagent:Claude Code')

  view.rerender(
    <AnswerModeMenu
      placement="down"
      answerers={{ value: 'subagent:Claude Code', onChange, agents: [{ name: 'Claude Code', kind: 'claude_code' }] }}
    />,
  )
  // The trigger names whoever answers now.
  expect(screen.getByRole('button', { name: /Preferences.*Claude Code/ })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /Preferences/ }))
  fireEvent.click(screen.getByRole('option', { name: /composer\.tray\.deeptutor/ }))
  expect(onChange).toHaveBeenLastCalledWith(null)
})

it('hides the Agents entry and footer without connected agents', () => {
  const view = render(<AgentLinkMenu placement="down" />)
  expect(screen.queryByRole('button', { name: /Agents/ })).not.toBeInTheDocument()
  expect(document.querySelector('.dt-tray-foot')).toBeNull()

  view.rerender(
    <AgentLinkMenu
      placement="down"
      agents={{ options: [], selected: null, onSelect: vi.fn() }}
    />,
  )
  expect(screen.queryByRole('button', { name: /Agents/ })).not.toBeInTheDocument()
  expect(document.querySelector('.dt-tray-foot')).toBeNull()
})

it('keeps consultation and its footer available with a connected agent', () => {
  const onSelect = vi.fn()
  render(
    <AgentLinkMenu
      placement="down"
      agents={{ options: [{ name: 'Codex', kind: 'codex' }], selected: null, onSelect }}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: /Agents/ }))
  expect(document.querySelector('.dt-tray-foot')).not.toBeNull()
  fireEvent.click(screen.getByRole('option', { name: /Codex/ }))
  expect(onSelect).toHaveBeenCalledWith('Codex')
})
