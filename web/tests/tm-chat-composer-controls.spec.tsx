// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The chat composer's ＋, mode, web search, persona, and knowledge-base controls.
 * What the controls make a turn send is in tests/tm-chat-requests.spec.tsx.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { applyWebSearchSwitch, webSearchToolOf } from '@/lib/web-search-tool'
import {
  cleanupTmChatPage,
  noop,
  personaListCalls,
  plus,
  resetTmChatPage,
  setMobile,
  state,
} from '@/tests/helpers/tm-chat-page-support'

vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ push: state.push, replace: state.replace }),
}))

const { GradusControls, ModeControl, PersonaControl, PlusMenu } = await import(
  '@/features/ui-layout/tm/composer/ComposerControls'
)

beforeEach(resetTmChatPage)
afterEach(cleanupTmChatPage)

describe('composer controls', () => {
  it('toolbar order: ＋, mode, persona — no web search button', () => {
    const { container } = render(
      <GradusControls
        options={{ mode: 'normal', onModeChange: noop, webSearch: { on: true, onChange: noop }, persona: { value: '', onChange: noop } }}
        plus={plus}
      />,
    )
    const buttons = [...container.querySelectorAll('button')].map(button => button.getAttribute('aria-label'))
    expect(buttons).toEqual(['Add', 'Chat mode: Normal mode', 'Persona: Default'])
    expect(screen.queryByRole('button', { name: 'Web search' })).toBeNull()
  })

  it('web search is a switch inside ＋, showing its state; it stays open when flipped', () => {
    const onChange = vi.fn()
    render(<GradusControls options={{ mode: 'normal', webSearch: { on: true, onChange } }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    const item = screen.getByRole('menuitemcheckbox', { name: 'Web search' })
    expect(item).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(item)
    expect(onChange).toHaveBeenCalledWith(false)
    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('learning mode: no web search switch in ＋', () => {
    render(<GradusControls options={{ mode: 'learning', onModeChange: noop, webSearch: { on: true, onChange: noop } }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(screen.queryByRole('menuitemcheckbox', { name: 'Web search' })).toBeNull()
  })

  it('no switch where web search is not available', () => {
    render(<GradusControls options={{ mode: 'normal', webSearch: null }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(screen.queryByRole('menuitemcheckbox', { name: 'Web search' })).toBeNull()
  })

  it('the persona menu lists the personas, checks the current one, and reports a choice', async () => {
    state.personas = [
      { name: '简洁助教', description: '短句，先给结论', source: 'user', read_only: false },
      { name: '苏格拉底', description: '多提问', source: 'admin', read_only: true },
    ]
    const onChange = vi.fn()
    render(<PersonaControl value="简洁助教" onChange={onChange} />)
    // The chip names the persona from the list (the stored value is an id),
    // so it shows the name once the list has loaded.
    fireEvent.click(await screen.findByRole('button', { name: 'Persona: 简洁助教' }))
    await waitFor(() => expect(screen.getAllByRole('menuitemradio')).toHaveLength(3))
    const items = screen.getAllByRole('menuitemradio')
    expect(items.map(item => item.querySelector('.tm-persona-label')?.textContent)).toEqual(['Default', '简洁助教', '苏格拉底'])
    expect(items[1]).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(items[1])
    expect(screen.getByRole('menuitem', { name: 'Manage personas' })).toHaveAttribute('href', '/space/personas')
    fireEvent.click(items[0])
    expect(onChange).toHaveBeenCalledWith('')
  })

  it('learning mode: the persona chip is greyed but opens to say why', () => {
    const reason = "Learning mode uses the tutor's own voice for now."
    render(<PersonaControl value="" disabledReason={reason} />)
    const chip = screen.getByRole('button', { name: 'Persona: Default' })
    expect(chip).toHaveAttribute('aria-disabled', 'true')
    expect(chip).not.toHaveAttribute('aria-haspopup')
    fireEvent.click(chip)
    expect(screen.getByRole('dialog', { name: 'Persona' })).toHaveTextContent(reason)
    expect(personaListCalls()).toHaveLength(0)
    fireEvent.keyDown(chip, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('a started conversation shows its mode as a static label, not a menu', () => {
    render(<ModeControl mode="learning" />)
    // The label reads the same as the chip but offers no control.
    const chip = screen.getByText('Learning mode').closest('.tm-composer-mode') as HTMLElement
    expect(chip).not.toBeNull()
    expect(chip.tagName).toBe('SPAN')
    expect(chip).toHaveAttribute('aria-label', 'Chat mode: Learning mode')
    expect(chip).toHaveAttribute('aria-disabled', 'true')
    expect(chip).not.toHaveAttribute('aria-haspopup')
    expect(screen.queryByRole('button')).toBeNull()
    fireEvent.click(chip)
    expect(screen.queryByRole('menu')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('the mode menu: radio items, the current one checked and focused; choosing the other reports it', () => {
    const onModeChange = vi.fn()
    render(<ModeControl mode="normal" onModeChange={onModeChange} />)
    fireEvent.click(screen.getByRole('button', { name: /^Chat mode:/ }))
    const menu = screen.getByRole('menu')
    const items = within(menu).getAllByRole('menuitemradio')
    expect(items.map(item => item.textContent)).toEqual([
      'Normal mode',
      'Learning mode',
    ])
    // Two choices, nothing else: no per-item hints, no closing note.
    expect(within(menu).getAllByRole('menuitemradio')).toHaveLength(2)
    expect([...menu.children].every(child => child.getAttribute('role') === 'menuitemradio')).toBe(true)
    expect(items[0]).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(items[0])
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(items[1])
    fireEvent.click(items[1])
    expect(onModeChange).toHaveBeenCalledWith('learning')
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('Escape closes the menu and returns focus to its button', () => {
    render(<ModeControl mode="normal" onModeChange={noop} />)
    const trigger = screen.getByRole('button', { name: /^Chat mode:/ })
    fireEvent.click(trigger)
    fireEvent.keyDown(screen.getAllByRole('menuitemradio')[0], { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(document.activeElement).toBe(trigger)
  })

  it('on a phone the menus are bottom sheets over a scrim', () => {
    setMobile(true)
    render(<ModeControl mode="normal" onModeChange={noop} />)
    fireEvent.click(screen.getByRole('button', { name: /^Chat mode:/ }))
    const menu = screen.getByRole('menu')
    expect(menu).toHaveClass('is-sheet')
    expect(document.activeElement).toBe(within(menu).getAllByRole('menuitemradio')[0])
    fireEvent.pointerDown(document.querySelector('.tm-sheet-scrim')!)
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('the ＋ menu: upload, knowledge bases, the two references; dividers are separators', () => {
    const onHistory = vi.fn()
    render(<PlusMenu {...plus} onHistory={onHistory} knowledge={{ bases: [{ name: 'Physics' }], selected: [], onToggle: noop }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    const menu = screen.getByRole('menu')
    expect(within(menu).getAllByRole('menuitem').map(item => item.textContent)).toEqual([
      'Upload file',
      'Knowledge bases',
      'Refer to a chat',
      'Refer to the question bank',
    ])
    expect(within(menu).getAllByRole('separator')).toHaveLength(1)
    // The menu holds nothing but its items and separators.
    expect([...menu.children].every(child => /^(menuitem|separator)/.test(child.getAttribute('role') ?? ''))).toBe(true)
    fireEvent.click(screen.getByRole('menuitem', { name: 'Refer to a chat' }))
    expect(onHistory).toHaveBeenCalled()
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('the knowledge submenu: → opens it, ← and Escape go back to 「知识库」', () => {
    const onToggle = vi.fn()
    render(<PlusMenu {...plus} knowledge={{ bases: [{ name: 'Physics' }], selected: ['Physics'], onToggle }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    const entry = screen.getByRole('menuitem', { name: /Knowledge bases/ })
    entry.focus()
    fireEvent.keyDown(entry, { key: 'ArrowRight' })
    const base = screen.getByRole('menuitemcheckbox', { name: 'Physics' })
    expect(base).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(base)
    fireEvent.click(base)
    expect(onToggle).toHaveBeenCalledWith('Physics')
    fireEvent.keyDown(base, { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
    fireEvent.keyDown(document.activeElement!, { key: 'Enter' })
    fireEvent.click(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
    fireEvent.keyDown(screen.getByRole('menuitemcheckbox', { name: 'Physics' }), { key: 'Escape' })
    expect(screen.getByRole('menu')).toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
  })

  it('no knowledge entry without knowledge bases', () => {
    render(<PlusMenu {...plus} knowledge={{ bases: [], selected: [], onToggle: noop }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(screen.queryByRole('menuitem', { name: /Knowledge bases/ })).toBeNull()
  })
})

describe('web search switch', () => {
  it('is available only when the tool is granted and configured', () => {
    expect(webSearchToolOf({ tools: [{ name: 'web_search', toggleable: true, available: true }], enabled_optional_tools: ['web_search'] }))
      .toEqual({ available: true, enabled: true })
    expect(webSearchToolOf({ tools: [{ name: 'web_search', toggleable: true, available: false }], enabled_optional_tools: [] }))
      .toEqual({ available: false, enabled: false })
    expect(webSearchToolOf({ tools: [], enabled_optional_tools: [] }).available).toBe(false)
    expect(webSearchToolOf(null).available).toBe(false)
  })

  it('overrides web search alone, within what the mode allows', () => {
    expect(applyWebSearchSwitch(['reason'], true, ['reason', 'web_search'])).toEqual(['reason', 'web_search'])
    expect(applyWebSearchSwitch(['web_search', 'reason'], false, ['reason', 'web_search'])).toEqual(['reason'])
    expect(applyWebSearchSwitch(['reason'], true, ['reason'])).toEqual(['reason'])
    expect(applyWebSearchSwitch(['web_search'], null, ['web_search'])).toEqual(['web_search'])
  })
})
