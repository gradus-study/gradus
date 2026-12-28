// Modified by the Gradus project, 2026.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import NoteWorkspace from '@/features/notes/components/NoteWorkspace'
import { initI18n } from '@/i18n/init'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { invalidateClientCache } from '@/core/client-cache'
import type { NotePage } from '@/lib/notes-api'
import { browserStorage } from '@/shared/storage'
import { jsonResponse, stubFetch, type RecordedFetch } from '@/tests/helpers/boundary'
import { composerText, replaceComposerText } from '@/tests/helpers/composer-editor'

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => '/co-writer/abcdef123456',
}))

initI18n('en')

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

/** The real editor, once its chunk has loaded. */
async function noteEditor(): Promise<HTMLElement> {
  let editor: HTMLElement | null = null
  await waitFor(
    () => {
      editor = screen.getByRole('textbox', { name: 'Note content' })
      expect(composerText(editor)).not.toBe('')
    },
    { timeout: 5000 }
  )
  return editor!
}

type RouteOverrides = {
  getNote?: () => Response | Promise<Response>
  saveNote?: (req: RecordedFetch) => Response | Promise<Response>
  createNote?: (req: RecordedFetch) => Response | Promise<Response>
}

function installFetch(overrides: RouteOverrides = {}) {
  return stubFetch(req => {
    if (req.pathname === '/api/auth/status') {
      return jsonResponse({ enabled: false, authenticated: false })
    }
    if (req.pathname === `/api/documents/${page.id}` && req.method === 'GET') {
      return overrides.getNote ? overrides.getNote() : jsonResponse({ ...page })
    }
    if (req.pathname === `/api/documents/${page.id}` && req.method === 'PUT') {
      if (overrides.saveNote) return overrides.saveNote(req)
      const patch = req.json() as Partial<NotePage>
      return jsonResponse({ ...page, ...patch, revision: page.revision + 1 })
    }
    if (req.pathname === `/api/documents/${page.id}/backlinks` && req.method === 'GET') {
      return jsonResponse({ pages: [] })
    }
    if (req.pathname === '/api/documents' && req.method === 'GET') {
      return jsonResponse({ documents: [{ ...page, preview: 'Body' }] })
    }
    if (req.pathname === '/api/documents' && req.method === 'POST') {
      return overrides.createNote
        ? overrides.createNote(req)
        : jsonResponse({ ...page, id: 'recovered' })
    }
    return undefined
  })
}

beforeEach(() => {
  localStorage.clear()
  invalidateAuthStatusCache()
  invalidateClientCache('')
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  invalidateAuthStatusCache()
  invalidateClientCache('')
})

it('preserves typing during a save and sends it with the acknowledged revision', async () => {
  let acknowledge!: (value: NotePage) => void
  let saveCalls = 0
  const { calls } = installFetch({
    saveNote: req => {
      saveCalls += 1
      if (saveCalls === 1) {
        return new Promise<Response>(resolve => {
          acknowledge = value => resolve(jsonResponse(value))
        })
      }
      const patch = req.json() as Partial<NotePage>
      return jsonResponse({
        ...page,
        content: patch.content!,
        revision: 3,
      })
    },
  })
  const saveRequests = () =>
    calls.filter(c => c.pathname === `/api/documents/${page.id}` && c.method === 'PUT')

  render(<NoteWorkspace docId={page.id} />)
  const editor = await noteEditor()
  vi.useFakeTimers()
  replaceComposerText(editor, 'First edit')
  await act(async () => {
    await vi.advanceTimersByTimeAsync(950)
  })
  await act(async () => {
    await Promise.resolve()
  })
  expect(saveRequests()).toHaveLength(1)
  replaceComposerText(editor, 'Later **Markdown**')
  await act(async () => acknowledge({ ...page, content: 'First edit', revision: 2 }))
  await act(async () => {
    await Promise.resolve()
  })
  expect(saveRequests()).toHaveLength(2)
  expect(saveRequests().at(-1)?.json()).toEqual({
    title: 'Initial',
    content: 'Later **Markdown**',
    expected_revision: 2,
  })
  expect(screen.getByText('Saved')).toBeTruthy()
  expect(composerText(editor)).toBe('Later **Markdown**')
  expect(browserStorage.readRaw('local', draftKey)).toBeNull()
})

it('keeps a rejected revision locally and recovers it independently after reload', async () => {
  let getCount = 0
  const { calls } = installFetch({
    getNote: () => {
      getCount += 1
      return getCount === 1
        ? jsonResponse({ ...page })
        : jsonResponse({ ...page, content: 'Remote edit', revision: 2 })
    },
    saveNote: () => jsonResponse({ detail: 'Revision conflict' }, 409),
    createNote: () => jsonResponse({ ...page, id: 'recovered' }),
  })
  const saveRequests = () =>
    calls.filter(c => c.pathname === `/api/documents/${page.id}` && c.method === 'PUT')
  const createRequests = () =>
    calls.filter(c => c.pathname === '/api/documents' && c.method === 'POST')

  render(<NoteWorkspace docId={page.id} />)
  const editor = await noteEditor()
  replaceComposerText(editor, 'Local edit')
  await screen.findByText('This note was edited elsewhere. Reload to keep your changes as a draft.')
  expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  expect(screen.getByRole('button', { name: 'Reload' })).toBeTruthy()
  expect(saveRequests()).toHaveLength(1)
  expect(JSON.parse(browserStorage.readRaw('local', draftKey)!).content).toBe('Local edit')
  fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
  await waitFor(() => expect(composerText(editor)).toBe('Remote edit'))
  // Showing the server's copy is not an edit: the unsaved draft stays as written.
  expect(JSON.parse(browserStorage.readRaw('local', draftKey)!).content).toBe('Local edit')
  expect(screen.getByText('Saved')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save draft as a new note' }))
  await waitFor(() => expect(createRequests()).toHaveLength(1))
  expect(createRequests()[0].json()).toEqual({
    title: 'Initial (Recovered draft)',
    parent_id: null,
    content: 'Local edit',
  })
  expect(saveRequests()).toHaveLength(1)
})

it('restores a same-revision draft and flushes it before a workspace switch', async () => {
  browserStorage.writeRaw(
    'local',
    draftKey,
    JSON.stringify({
      title: page.title,
      content: 'Recovered **Markdown**',
      revision: 1,
    })
  )
  const { calls } = installFetch({
    saveNote: () => jsonResponse({ ...page, content: 'Recovered **Markdown**', revision: 2 }),
  })
  const saveRequests = () =>
    calls.filter(c => c.pathname === `/api/documents/${page.id}` && c.method === 'PUT')

  render(<NoteWorkspace docId={page.id} />)
  const editor = await noteEditor()
  expect(composerText(editor)).toBe('Recovered **Markdown**')
  const pending: Promise<void>[] = []
  await act(async () => {
    window.dispatchEvent(new CustomEvent('deeptutor:before-workspace-switch', { detail: pending }))
    await Promise.all(pending)
  })
  expect(pending).toHaveLength(1)
  expect(saveRequests()).toHaveLength(1)
  expect(saveRequests()[0].json()).toEqual({
    title: page.title,
    content: 'Recovered **Markdown**',
    expected_revision: 1,
  })
  expect(browserStorage.readRaw('local', draftKey)).toBeNull()
})
