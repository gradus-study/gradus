// MIT-licensed project file (not derived from DeepTutor sources).
/** History and question-bank reference panels in the chat composer. */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  cleanupTmChatPage,
  noop,
  recorded,
  resetTmChatPage,
  state,
} from '@/tests/helpers/tm-chat-page-support'

vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ push: state.push, replace: state.replace }),
}))

beforeEach(resetTmChatPage)
afterEach(cleanupTmChatPage)

describe('reference panels', () => {
  const anchor = { current: document.createElement('div') }
  const session = (id: string, title: string, count: number) => ({
    id, session_id: id, title, created_at: 1, updated_at: 1_794_800_000, message_count: count, last_message: '',
  })

  beforeEach(() => {
    state.sessions = [
      session('a', '根轨迹的画法', 6),
      session('b', '题库导入检查', 2),
      session('cur', '这一段', 4),
    ]
    state.searchResults = [session('b', '题库导入检查', 2)]
  })

  it('history: one column without the current chat; choose, apply, and the panel reports the choice', async () => {
    const { HistoryReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    const onApply = vi.fn()
    const onClose = vi.fn()
    render(<HistoryReferencePanel open onClose={onClose} onApply={onApply} anchorRef={anchor} currentSessionId="cur" />)
    const dialog = await screen.findByRole('dialog', { name: 'Refer to a chat' })
    const boxes = await within(dialog).findAllByRole('checkbox')
    expect(boxes).toHaveLength(2)
    expect(within(dialog).getByText('题库导入检查').closest('.tm-ref-row')).toHaveTextContent('2 messages')
    const apply = within(dialog).getByRole('button', { name: 'Refer' })
    expect(apply).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(boxes[1])
    fireEvent.click(within(dialog).getByRole('button', { name: 'Refer to 1' }))
    expect(onApply).toHaveBeenCalledWith([{ sessionId: 'b', title: '题库导入检查' }])
    expect(onClose).toHaveBeenCalled()
  })

  it('history: the search field takes focus, and searching asks the server', async () => {
    const { HistoryReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    render(<HistoryReferencePanel open onClose={noop} onApply={noop} anchorRef={anchor} />)
    const field = await screen.findByRole('searchbox', { name: 'Search' })
    expect(document.activeElement).toBe(field)
    fireEvent.change(field, { target: { value: '题库' } })
    await waitFor(() =>
      expect(
        recorded.some(
          (call) =>
            call.pathname === '/api/sessions/search' &&
            call.searchParams.get('q') === '题库' &&
            call.searchParams.get('limit') === '50' &&
            call.searchParams.get('offset') === '0',
        ),
      ).toBe(true),
    )
  })

  it('question bank: switching filters keeps the same list area and says when a filter is empty', async () => {
    const { QuestionBankReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    render(<QuestionBankReferencePanel open onClose={noop} onApply={noop} anchorRef={anchor} />)
    const dialog = await screen.findByRole('dialog', { name: 'Refer to the question bank' })
    await within(dialog).findByText('求极限 lim (1−cos x)/x²')
    const list = dialog.querySelector('.tm-ref-list')
    fireEvent.click(within(dialog).getByRole('radio', { name: 'Wrong' }))
    expect(await within(dialog).findByText('No wrong answers')).toBeInTheDocument()
    expect(dialog.querySelector('.tm-ref-list')).toBe(list)
    expect(within(dialog).getByRole('radio', { name: 'Wrong' })).toHaveAttribute('aria-checked', 'true')
  })

  it('closing keeps the selection; Escape closes', async () => {
    const { QuestionBankReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    const onClose = vi.fn()
    const { rerender } = render(<QuestionBankReferencePanel open onClose={onClose} onApply={noop} anchorRef={anchor} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: /求极限/ }))
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onClose).toHaveBeenCalled()
    rerender(<QuestionBankReferencePanel open={false} onClose={onClose} onApply={noop} anchorRef={anchor} />)
    rerender(<QuestionBankReferencePanel open onClose={onClose} onApply={noop} anchorRef={anchor} />)
    expect(await screen.findByRole('checkbox', { name: /求极限/ })).toBeChecked()
  })
})
