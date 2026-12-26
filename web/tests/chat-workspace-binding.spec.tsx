// Modified by the Gradus project, 2026.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { WorkspacePill } from '@/components/workspaces/WorkspacePill'
import { useWorkspaceBinding } from '@/hooks/useWorkspaceBinding'
import type { ChatWorkspaceRegistration, ServerFolderListing } from '@/lib/workspaces-api'
import WorkspaceSettingsSection from '@/features/settings/sections/WorkspaceSettingsSection'
import { buildStartTurnInput } from '@/features/chat/controllers/buildStartTurnInput'
import { initI18n } from '@/i18n/init'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { invalidateClientCache } from '@/lib/client-cache'
import { registerWorkspaceNavigator } from '@/lib/workspace-scope'
import { installBrowserDatabase } from './helpers/browser-database'
import { jsonResponse, stubFetch, type RecordedFetch } from './helpers/boundary'

initI18n('en')

const workspace: ChatWorkspaceRegistration = {
  workspace_id: 'ws_a',
  kind: 'workspace',
  follows_root: true,
  display_name: 'Algebra',
  path: '/materials/algebra',
  archived: false,
  status: 'ready',
  error: '',
  created_at: '',
}

let state = {
  sessionKey: 'draft-a',
  sessionId: null as string | null,
  workspaceId: null as string | null,
  isStreaming: false,
}
const configure = vi.fn()
const navigateSpy = vi.fn()
let unregisterNavigator: (() => void) | undefined
let recorded: RecordedFetch[] = []
let folderListing: ServerFolderListing | null = null
let onMoveRequest: ((request: RecordedFetch) => Response | Promise<Response>) | null = null
let onMigrateRequest: ((request: RecordedFetch) => Response | Promise<Response>) | null = null

function BindingHarness() {
  const binding = useWorkspaceBinding(state, configure)
  return (
    <WorkspacePill
      workspaces={[workspace]}
      workspaceId={state.workspaceId || ''}
      onSelect={binding.selectWorkspace}
      error={binding.error}
      disabled={state.isStreaming || binding.pending}
    />
  )
}
function openPicker() {
  fireEvent.click(screen.getByRole('button', { name: 'Conversation workspace' }))
}
function pickAlgebra() {
  openPicker()
  fireEvent.click(screen.getByRole('menuitemradio', { name: 'Algebra' }))
}

beforeEach(() => {
  vi.clearAllMocks()
  invalidateClientCache('')
  invalidateAuthStatusCache()
  installBrowserDatabase()
  window.history.replaceState(null, '', '/chat')
  state = { sessionKey: 'draft-a', sessionId: null, workspaceId: null, isStreaming: false }
  folderListing = null
  onMoveRequest = null
  onMigrateRequest = null
  unregisterNavigator = registerWorkspaceNavigator(navigateSpy)

  const stub = stubFetch(async (request) => {
    if (request.pathname === '/api/auth/status') {
      return jsonResponse({ enabled: true, authenticated: true, user_id: 'u1' })
    }
    if (request.pathname === '/api/settings/workspace/registrations' && request.method === 'GET') {
      return jsonResponse({ root: '/root', workspaces: [workspace] })
    }
    if (request.pathname === '/api/settings/workspace/registrations' && request.method === 'POST') {
      return jsonResponse({ workspace })
    }
    if (
      request.pathname.startsWith('/api/settings/workspace/registrations/') &&
      request.method === 'PATCH'
    ) {
      return jsonResponse({ workspace })
    }
    if (
      request.pathname === '/api/settings/workspace/registrations/migrate-root' ||
      request.pathname.endsWith('/migrate')
    ) {
      if (onMigrateRequest) return onMigrateRequest(request)
      return jsonResponse({ root: '/new-root', workspaces: [workspace] })
    }
    if (request.pathname === '/api/settings/workspace/folders') {
      return jsonResponse(
        folderListing ?? { roots: [], path: '', name: '', parent: null, folders: [], truncated: false },
      )
    }
    if (request.pathname === '/api/settings/workspace/resources') {
      return jsonResponse({ skills: [], mcp: [], knowledge_bases: [] })
    }
    if (
      request.pathname.startsWith('/api/sessions/') &&
      request.pathname.endsWith('/organization') &&
      request.method === 'PATCH'
    ) {
      if (onMoveRequest) return onMoveRequest(request)
      return jsonResponse({ session: {} })
    }
    return undefined
  })
  recorded = stub.calls
})

afterEach(() => {
  unregisterNavigator?.()
  vi.unstubAllGlobals()
  cleanup()
})

const saveCalls = () =>
  recorded.filter(
    (call) =>
      (call.pathname === '/api/settings/workspace/registrations' && call.method === 'POST') ||
      (call.pathname.startsWith('/api/settings/workspace/registrations/') && call.method === 'PATCH'),
  )
const migrateCalls = () =>
  recorded.filter(
    (call) =>
      call.pathname === '/api/settings/workspace/registrations/migrate-root' ||
      call.pathname.endsWith('/migrate'),
  )
const moveCalls = () =>
  recorded.filter(
    (call) =>
      call.pathname.startsWith('/api/sessions/') &&
      call.pathname.endsWith('/organization') &&
      call.method === 'PATCH',
  )

it('selects an existing server directory without renaming or rewriting its resources', async () => {
  folderListing = {
    roots: [{ name: 'materials', path: '/materials' }],
    path: workspace.path,
    name: 'algebra',
    parent: '/materials',
    folders: [],
    truncated: false,
  }
  render(<BindingHarness />)
  openPicker()
  fireEvent.click(screen.getByRole('menuitem', { name: 'Choose a server folder' }))
  await screen.findByText('No subfolders')
  fireEvent.click(screen.getByRole('button', { name: 'Select this folder' }))
  await waitFor(() => expect(navigateSpy).toHaveBeenCalledWith('/chat?dt_workspace=ws_a'))
  expect(saveCalls()).toHaveLength(0)
})

it('binds a draft and preserves omitted versus explicit null on the wire', async () => {
  render(<BindingHarness />)
  pickAlgebra()
  expect(configure).not.toHaveBeenCalled()
  expect(moveCalls()).toHaveLength(0)
  await waitFor(() => expect(navigateSpy).toHaveBeenCalledWith('/chat?dt_workspace=ws_a'))
  expect(buildStartTurnInput({ content: 'hello', workspaceId: 'ws_a' }).workspace_id).toBe('ws_a')
  expect(buildStartTurnInput({ content: 'hello', workspaceId: null }).workspace_id).toBeNull()
  expect(buildStartTurnInput({ content: 'continue', sessionId: 'existing' })).not.toHaveProperty(
    'workspace_id'
  )
})
it('persists a move before updating the existing session UI', async () => {
  state.sessionId = 'existing'
  state.workspaceId = 'ws_a'
  render(<BindingHarness />)
  openPicker()
  fireEvent.click(screen.getByRole('button', { name: 'Default workspace' }))
  await waitFor(() =>
    expect(configure).toHaveBeenCalledWith({ workspaceId: null }, 'draft-a')
  )
  expect(moveCalls()).toHaveLength(1)
  expect(moveCalls()[0].pathname).toBe('/api/sessions/existing/organization')
  expect(moveCalls()[0].json()).toEqual({ workspace_id: null })
})
it('keeps the source session key if the user switches while a move is pending', async () => {
  state.sessionId = 'existing'
  let resolve!: () => void
  onMoveRequest = () =>
    new Promise<Response>(done => {
      resolve = () => done(jsonResponse({ session: {} }))
    })
  render(<BindingHarness />)
  pickAlgebra()
  state = { ...state, sessionKey: 'draft-b', sessionId: 'other' }
  await act(async () => resolve())
  expect(configure).toHaveBeenCalledWith({ workspaceId: 'ws_a' }, 'draft-a')
})
it('keeps ownership on failure and disables moving a running turn', async () => {
  state.sessionId = 'existing'
  onMoveRequest = () => Promise.reject(new Error('Turn is running'))
  const { rerender } = render(<BindingHarness />)
  pickAlgebra()
  expect(await screen.findByRole('alert')).toHaveTextContent('Turn is running')
  expect(configure).not.toHaveBeenCalled()
  state.isStreaming = true
  rerender(<BindingHarness />)
  expect(screen.getByRole('button', { name: 'Conversation workspace' })).toBeDisabled()
})
it('creates managed folders and registers existing folders from settings', async () => {
  render(<WorkspaceSettingsSection />)
  await screen.findByText('/materials/algebra')
  fireEvent.click(screen.getByRole('button', { name: 'New workspace' }))
  fireEvent.change(screen.getByPlaceholderText('e.g. Probability'), {
    target: { value: 'Geometry' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Create workspace' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(1))
  expect(saveCalls()[0].method).toBe('POST')
  expect(saveCalls()[0].json()).toEqual({
    name: 'Geometry',
    resources: { skills: null, mcp: null, knowledge_bases: null },
  })
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Create workspace' })).toBeNull())
  fireEvent.click(screen.getByRole('button', { name: 'New workspace' }))
  fireEvent.change(screen.getByPlaceholderText('e.g. Probability'), {
    target: { value: 'Research' },
  })
  fireEvent.change(screen.getByPlaceholderText('Leave empty to create under root'), {
    target: { value: '/my/research' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Create workspace' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(2))
  expect(saveCalls()[1].method).toBe('POST')
  expect(saveCalls()[1].json()).toEqual({
    name: 'Research',
    path: '/my/research',
    resources: { skills: null, mcp: null, knowledge_bases: null },
  })
})

it('migrates the root through the explicit location action', async () => {
  render(<WorkspaceSettingsSection />)
  await screen.findByText('/materials/algebra')
  fireEvent.change(screen.getByLabelText('Workspace root folder'), {
    target: { value: '/new-root' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Migrate to new root' }))
  await waitFor(() => expect(migrateCalls()).toHaveLength(1))
  expect(migrateCalls()[0].pathname).toBe('/api/settings/workspace/registrations/migrate-root')
  expect(migrateCalls()[0].json()).toEqual({ path: '/new-root' })
})

it('hides system, general, archived and invalid workspaces as new chat destinations', () => {
  render(<WorkspacePill workspaces={[
    { ...workspace, workspace_id: 'system', display_name: 'System', kind: 'system' },
    { ...workspace, workspace_id: 'general', display_name: 'General', kind: 'general' },
    { ...workspace, workspace_id: 'archive', display_name: 'Archive', archived: true },
    { ...workspace, workspace_id: 'invalid', display_name: 'Invalid', status: 'invalid' },
    workspace,
  ]} workspaceId="ws_a" onSelect={configure} />)
  openPicker()
  expect(screen.getByRole('button', { name: 'Default workspace' })).toBeInTheDocument()
  expect(screen.getByRole('menuitemradio', { name: 'Invalid' })).toBeDisabled()
  expect(screen.queryByRole('menuitemradio', { name: 'System' })).toBeNull()
  expect(screen.queryByRole('menuitemradio', { name: 'General' })).toBeNull()
  expect(screen.queryByRole('menuitemradio', { name: 'Archive' })).toBeNull()
})

it('blocks duplicate moves while persistence is pending', async () => {
  state.sessionId = 'existing'
  let resolve!: () => void
  onMoveRequest = () =>
    new Promise<Response>(done => {
      resolve = () => done(jsonResponse({ session: {} }))
    })
  render(<BindingHarness />)
  pickAlgebra()
  expect(screen.getByRole('button', { name: 'Conversation workspace' })).toBeDisabled()
  expect(configure).not.toHaveBeenCalled()
  await act(async () => resolve())
  expect(configure).toHaveBeenCalledOnce()
})

it('renames and archives a workspace through its row actions', async () => {
  render(<WorkspaceSettingsSection />)
  await screen.findByText('Algebra')
  fireEvent.click(screen.getByRole('button', { name: 'Rename workspace' }))
  fireEvent.change(screen.getByLabelText('Workspace name'), { target: { value: 'Geometry' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(1))
  expect(saveCalls()[0].method).toBe('PATCH')
  expect(saveCalls()[0].pathname).toBe('/api/settings/workspace/registrations/ws_a')
  expect(saveCalls()[0].json()).toEqual({ name: 'Geometry' })
  await waitFor(() => expect(screen.queryByLabelText('Workspace name')).toBeNull())
  fireEvent.click(screen.getByRole('button', { name: 'Archive workspace' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(2))
  expect(saveCalls()[1].method).toBe('PATCH')
  expect(saveCalls()[1].pathname).toBe('/api/settings/workspace/registrations/ws_a')
  expect(saveCalls()[1].json()).toEqual({ archived: true })
})

it('keeps a failed migration form open with its destination and error', async () => {
  onMigrateRequest = () => jsonResponse({ detail: 'Destination already exists' }, 409)
  render(<WorkspaceSettingsSection />)
  await screen.findByText('Algebra')
  fireEvent.click(screen.getByRole('button', { name: 'Move folder' }))
  fireEvent.change(screen.getByLabelText('New storage folder'), { target: { value: '/existing' } })
  fireEvent.click(screen.getByRole('button', { name: 'Start migration' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Destination already exists')
  expect(screen.getByLabelText('New storage folder')).toHaveValue('/existing')
  expect(migrateCalls()).toHaveLength(1)
  expect(migrateCalls()[0].pathname).toBe('/api/settings/workspace/registrations/ws_a/migrate')
  expect(migrateCalls()[0].json()).toEqual({ path: '/existing' })
})

it('saves an explicit empty resource selection without changing other resource types', async () => {
  render(<WorkspaceSettingsSection />)
  fireEvent.click(await screen.findByRole('button', { name: 'Assigned resources' }))
  fireEvent.change(screen.getAllByRole('combobox')[0], { target: { value: 'selected' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(1))
  expect(saveCalls()[0].method).toBe('PATCH')
  expect(saveCalls()[0].pathname).toBe('/api/settings/workspace/registrations/ws_a')
  expect(saveCalls()[0].json()).toEqual({
    resources: { skills: [], mcp: null, knowledge_bases: null },
  })
})
