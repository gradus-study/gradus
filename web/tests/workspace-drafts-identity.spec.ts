import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const { status } = vi.hoisted(() => ({ status: vi.fn() }))
vi.mock('@/lib/auth', () => ({ fetchAuthStatus: status }))

import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'
import { currentWorkspaceDraftLocation, saveWorkspaceDraft } from '@/lib/workspace-drafts'

beforeEach(() => {
  status.mockReset()
  vi.stubGlobal('indexedDB', {
    open: vi.fn(() => {
      throw new Error('indexedDB should not be reached')
    }),
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  updateRecoveryPrincipal(null)
})

it.each([
  null,
  { enabled: false, authenticated: false },
  { enabled: false, authenticated: true },
  { enabled: true, authenticated: false, user_id: 'stored-user' },
])('refuses a draft without an authenticated account: %j', async value => {
  status.mockResolvedValue(value)
  await expect(saveWorkspaceDraft({ text: 'draft', attachments: [] })).rejects.toThrow(
    'Account identity is unavailable'
  )
})

it('keeps saving for the account of this page while the server cannot be reached', async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: 'u1' })
  status.mockResolvedValue(null)
  const opened = vi.fn(() => {
    throw new Error('storage reached')
  })
  vi.stubGlobal('indexedDB', { open: opened })
  await expect(saveWorkspaceDraft({ text: 'draft', attachments: [] })).rejects.toThrow(
    'storage reached'
  )
  vi.unstubAllGlobals()
  updateRecoveryPrincipal(null)
})

it('does not store what one account wrote under the one another tab signed in since', async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: 'x' })
  const written = currentWorkspaceDraftLocation()
  // As fetchAuthStatus does when another tab has changed the cookie.
  status.mockImplementation(async () => {
    const next = { enabled: true, authenticated: true, user_id: 'y' }
    updateRecoveryPrincipal(next)
    return next
  })
  const opened = vi.fn()
  vi.stubGlobal('indexedDB', { open: opened })
  await expect(
    saveWorkspaceDraft({ text: 'typed by X', attachments: [] }, written)
  ).rejects.toThrow('Another account has signed in')
  expect(opened).not.toHaveBeenCalled()
  vi.unstubAllGlobals()
  updateRecoveryPrincipal(null)
})
