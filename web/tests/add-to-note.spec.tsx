import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import AddToNote from '@/features/notes/components/AddToNote'
import { createNote, listNotes, noteRequest } from '@/lib/notes-api'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))
vi.mock('@/lib/notes-api', () => ({
  createNote: vi.fn(), listNotes: vi.fn(), noteRequest: vi.fn(),
}))
beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(listNotes).mockResolvedValue({ documents: [] })
})
afterEach(cleanup)

it('retries a failed clip in the same new note without creating duplicate notes', async () => {
  vi.mocked(createNote).mockResolvedValue({
    id: 'new-note', title: 'An answer', content: '', revision: 1,
    parent_id: null, icon: '', cover: '', pinned: false, created_at: 1, updated_at: 1,
  })
  vi.mocked(noteRequest)
    .mockRejectedValueOnce(new Error('Clip failed'))
    .mockResolvedValueOnce({})
  render(<AddToNote title="An answer" markdown="**Answer**" sourceUrl="/chat/session" sourceId="session" />)
  fireEvent.click(screen.getByRole('button', { name: 'Save to note' }))
  await screen.findByRole('menu', { name: 'Target note' })
  fireEvent.click(screen.getByRole('menuitem', { name: 'New note' }))
  await screen.findByRole('alert')
  fireEvent.click(screen.getByRole('menuitem', { name: 'New note' }))
  await screen.findByRole('link', { name: 'Open note' })
  expect(createNote).toHaveBeenCalledTimes(1)
  expect(noteRequest).toHaveBeenLastCalledWith('/new-note/clips', {
    title: 'An answer', markdown: '**Answer**\n\n[Source conversation](/chat/session)',
    source_url: '', source_id: 'session',
  })
})

it('appends the answer to the selected existing note', async () => {
  vi.mocked(listNotes).mockResolvedValue({ documents: [{
    id: 'existing', title: 'Existing note', preview: '', revision: 4,
    parent_id: null, icon: '', pinned: false, created_at: 1, updated_at: 1,
  }] })
  vi.mocked(noteRequest).mockResolvedValue({})
  render(<AddToNote title="Answer" markdown="One response" />)
  fireEvent.click(screen.getByRole('button', { name: 'Save to note' }))
  fireEvent.click(await screen.findByRole('menuitem', { name: 'Existing note' }))
  await waitFor(() => expect(noteRequest).toHaveBeenCalledWith('/existing/clips', {
    title: 'Answer', markdown: 'One response', source_url: '', source_id: '',
  }))
  expect(createNote).not.toHaveBeenCalled()
})

it('lists new note first and pinned notes before unpinned notes', async () => {
  vi.mocked(listNotes).mockResolvedValue({ documents: [
    { id: 'recent', title: 'Recent note', preview: '', revision: 1, parent_id: null, icon: '', pinned: false, created_at: 1, updated_at: 3 },
    { id: 'pinned-old', title: 'Pinned old note', preview: '', revision: 1, parent_id: null, icon: '', pinned: true, created_at: 1, updated_at: 1 },
    { id: 'pinned-new', title: 'Pinned new note', preview: '', revision: 1, parent_id: null, icon: '', pinned: true, created_at: 1, updated_at: 2 },
  ] })
  render(<AddToNote title="Answer" markdown="One response" />)
  fireEvent.click(screen.getByRole('button', { name: 'Save to note' }))
  const items = await screen.findAllByRole('menuitem')
  expect(items.map(item => item.textContent)).toEqual([
    'New note', 'Pinned new note', 'Pinned old note', 'Recent note',
  ])
})

it('sends plain Markdown without presentation directives', async () => {
  vi.mocked(listNotes).mockResolvedValue({ documents: [{
    id: 'existing', title: 'Existing note', preview: '', revision: 1,
    parent_id: null, icon: '', pinned: false, created_at: 1, updated_at: 1,
  }] })
  vi.mocked(noteRequest).mockResolvedValue({})
  const markdown = [
    'As shown :cite[1], with $x^2$.',
    '',
    ':::references[参考与引用]',
    '::ref[Proakis, \\*Digital Signal Processing\\* \\[M\\]. p. 235.]{n="1"}',
    ':::',
  ].join('\n')
  render(<AddToNote title="Answer" markdown={markdown} sourceUrl="/chat/9725" sourceId="9725" />)
  fireEvent.click(screen.getByRole('button', { name: 'Save to note' }))
  fireEvent.click(await screen.findByRole('menuitem', { name: 'Existing note' }))
  await waitFor(() => expect(noteRequest).toHaveBeenCalled())
  const sent = (vi.mocked(noteRequest).mock.calls[0][1] as { markdown: string }).markdown
  expect(sent).not.toMatch(/:::|::ref|\{n=/)
  expect(sent).toContain('[1], with $x^2$.')
  expect(sent).toContain('1. Proakis, *Digital Signal Processing* [M]. p. 235.')
  expect(sent).toContain('(/chat/9725)')
})
