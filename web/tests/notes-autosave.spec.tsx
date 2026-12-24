// Modified by the Gradus project, 2026.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import NoteWorkspace from '@/features/notes/components/NoteWorkspace'
import { createNote, getNote, listNotes, noteRequest, saveNote, type NotePage } from '@/lib/notes-api'
import { browserStorage } from '@/shared/storage'

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
// Like real i18next, hand out one stable `t`; a fresh one per render re-runs the load effect.
const i18n = vi.hoisted(() => ({ t: (key: string) => key }))
vi.mock('react-i18next', () => ({ useTranslation: () => i18n }))
vi.mock('@/hooks/useAuthStatus', () => ({
  useAuthStatus: () => ({ statusAvailable: true, loading: false, enabled: false }),
}))
vi.mock('@/lib/notes-api', () => ({
  getNote: vi.fn(),
  listNotes: vi.fn(),
  saveNote: vi.fn(),
  createNote: vi.fn(),
  noteRequest: vi.fn(),
}))
vi.mock('@/components/editor/MarkdownEditor', () => ({
  MarkdownEditor: ({ value, onChange, ariaLabel }: { value: string; onChange: (value: string) => void; ariaLabel: string }) => (
    <textarea aria-label={ariaLabel} value={value} onChange={event => onChange(event.target.value)} />
  ),
}))
vi.mock('@/features/notes/components/NotePageHead', () => ({ default: () => null }))
vi.mock('@/features/notes/components/NoteTopBar', () => ({
  default: ({ status }: { status: string }) => <output>{status}</output>,
}))

const page: NotePage = {
  id: 'abcdef123456',
  title: 'Initial',
  content: 'Body',
  parent_id: null,
  icon: '',
  cover: '',
  pinned: false,
  revision: 1,
  created_at: 1,
  updated_at: 1,
}
const draftKey = `deeptutor.notes.draft:local:${page.id}`

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  vi.mocked(getNote).mockResolvedValue({ ...page })
  vi.mocked(listNotes).mockResolvedValue({ documents: [{ ...page, preview: 'Body' }] })
  vi.mocked(noteRequest).mockResolvedValue({ pages: [] })
})
afterEach(cleanup)

it('preserves typing during a save and sends it with the acknowledged revision', async () => {
  let acknowledge!: (value: NotePage) => void
  vi.mocked(saveNote)
    .mockImplementationOnce(() => new Promise(resolve => { acknowledge = resolve }))
    .mockImplementationOnce(async (_id, patch) => ({
      ...page,
      content: patch.content!,
      revision: 3,
    }))
  render(<NoteWorkspace docId={page.id} />)
  const editor = await screen.findByRole('textbox', { name: 'Note content' })
  fireEvent.change(editor, { target: { value: 'First edit' } })
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 950))
  })
  await waitFor(() => expect(saveNote).toHaveBeenCalledTimes(1))
  fireEvent.change(editor, { target: { value: 'Later **Markdown**' } })
  await act(async () => acknowledge({ ...page, content: 'First edit', revision: 2 }))
  await waitFor(() => expect(saveNote).toHaveBeenCalledTimes(2))
  expect(saveNote).toHaveBeenLastCalledWith(page.id, {
    title: 'Initial',
    content: 'Later **Markdown**',
    expected_revision: 2,
  })
  await waitFor(() => expect(screen.getByText('Saved')).toBeTruthy())
  expect((editor as HTMLTextAreaElement).value).toBe('Later **Markdown**')
  expect(browserStorage.readRaw('local', draftKey)).toBeNull()
})

it('keeps a rejected revision locally and recovers it independently after reload', async () => {
  vi.mocked(saveNote).mockRejectedValue(Object.assign(new Error('Revision conflict'), { status: 409 }))
  vi.mocked(getNote)
    .mockResolvedValueOnce({ ...page })
    .mockResolvedValueOnce({ ...page, content: 'Remote edit', revision: 2 })
  vi.mocked(createNote).mockResolvedValue({ ...page, id: 'recovered' })
  render(<NoteWorkspace docId={page.id} />)
  const editor = await screen.findByRole('textbox', { name: 'Note content' })
  fireEvent.change(editor, { target: { value: 'Local edit' } })
  await screen.findByText('This note was edited elsewhere. Reload to keep your changes as a draft.')
  expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  expect(screen.getByRole('button', { name: 'Reload' })).toBeTruthy()
  expect(saveNote).toHaveBeenCalledTimes(1)
  expect(JSON.parse(browserStorage.readRaw('local', draftKey)!).content).toBe('Local edit')
  fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
  await waitFor(() => expect((editor as HTMLTextAreaElement).value).toBe('Remote edit'))
  fireEvent.click(screen.getByRole('button', { name: 'Save draft as a new note' }))
  await waitFor(() => expect(createNote).toHaveBeenCalledWith(
    'Initial (Recovered draft)', null, 'Local edit',
  ))
  expect(saveNote).toHaveBeenCalledTimes(1)
})

it('restores a same-revision draft and flushes it before a workspace switch', async () => {
  browserStorage.writeRaw('local', draftKey, JSON.stringify({
    title: page.title, content: 'Recovered **Markdown**', revision: 1,
  }))
  vi.mocked(saveNote).mockResolvedValue({ ...page, content: 'Recovered **Markdown**', revision: 2 })
  render(<NoteWorkspace docId={page.id} />)
  const editor = await screen.findByRole('textbox', { name: 'Note content' })
  expect((editor as HTMLTextAreaElement).value).toBe('Recovered **Markdown**')
  const pending: Promise<void>[] = []
  await act(async () => {
    window.dispatchEvent(new CustomEvent('deeptutor:before-workspace-switch', { detail: pending }))
    await Promise.all(pending)
  })
  expect(pending).toHaveLength(1)
  expect(saveNote).toHaveBeenCalledWith(page.id, {
    title: page.title, content: 'Recovered **Markdown**', expected_revision: 1,
  })
  expect(browserStorage.readRaw('local', draftKey)).toBeNull()
})
