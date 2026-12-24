import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  replace: vi.fn(),
  config: vi.fn(),
  status: vi.fn(),
  params: new URLSearchParams(),
}))

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: mocks.replace }),
  useSearchParams: () => mocks.params,
}))
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))
vi.mock('@/lib/auth', () => ({
  fetchAccountConfig: mocks.config,
  fetchAuthStatus: mocks.status,
  unifiedLoginHref: (target: string) =>
    `/api/auth/oidc/login?${new URLSearchParams({ next: target })}`,
}))

import LoginPage from '@/app/(auth)/login/page'

const HREF = '/api/auth/oidc/login?next=%2Flearning%2Fpractice'
const leave = vi.fn()

describe('Casdoor login UI', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.status.mockResolvedValue({ authenticated: false })
    mocks.config.mockResolvedValue({ account_backend: 'casdoor', oidc_enabled: true })
    mocks.params = new URLSearchParams('next=/learning/practice')
    sessionStorage.clear()
    vi.stubGlobal('location', { ...window.location, hash: '', replace: leave, reload: vi.fn() })
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('goes straight to the unified account without showing a button', async () => {
    render(<LoginPage />)
    await waitFor(() => expect(leave).toHaveBeenCalledWith(HREF))
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('returns a signed-in person to the page they asked for', async () => {
    mocks.status.mockResolvedValue({ authenticated: true })
    render(<LoginPage />)
    await waitFor(() => expect(mocks.replace).toHaveBeenCalledWith('/learning/practice'))
    expect(leave).not.toHaveBeenCalled()
  })

  it('goes on by itself again after a quick sign-out', async () => {
    render(<LoginPage />)
    await waitFor(() => expect(leave).toHaveBeenCalledTimes(1))
    cleanup()
    render(<LoginPage />)
    await waitFor(() => expect(leave).toHaveBeenCalledTimes(2))
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('waits for a click when signing in keeps leading back here, then recovers', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(1_000_000)
    for (let round = 1; round <= 3; round++) {
      render(<LoginPage />)
      await waitFor(() => expect(leave).toHaveBeenCalledTimes(round))
      cleanup()
    }
    render(<LoginPage />)
    expect(await screen.findByRole('link', { name: 'auth.unifiedSignIn' })).toHaveAttribute('href', HREF)
    expect(leave).toHaveBeenCalledTimes(3)
    cleanup()
    now.mockReturnValue(1_015_000)
    render(<LoginPage />)
    await waitFor(() => expect(leave).toHaveBeenCalledTimes(4))
    now.mockRestore()
  })

  it('waits for a click when the session could not be checked', async () => {
    mocks.status.mockResolvedValue(null)
    render(<LoginPage />)
    await screen.findByRole('link', { name: 'auth.unifiedSignIn' })
    expect(leave).not.toHaveBeenCalled()
  })

  it('does not expose password login when config cannot be loaded', async () => {
    mocks.config.mockResolvedValue(null)
    render(<LoginPage />)
    await screen.findByText('auth.configUnavailable')
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(leave).not.toHaveBeenCalled()
  })

  it('stays, and says so, when the unified account may still be signed in', async () => {
    mocks.params = new URLSearchParams('sso=may_remain')
    render(<LoginPage />)
    expect(await screen.findByText('auth.ssoMayRemain')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'auth.unifiedSignIn' })).toBeInTheDocument()
    expect(leave).not.toHaveBeenCalled()
  })
})
