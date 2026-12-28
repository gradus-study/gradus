// Modified by the Gradus project, 2026.
import { invalidateClientCache } from '@/core/client-cache'
import { browserStorage } from '@/shared/storage'
import { apiFetch, apiUrl } from '@/core/http/client'
import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'
import type { components } from '@/contracts/generated/api'

export type AccountConfig = components['schemas']['AccountConfigResponse']

export async function fetchAccountConfig(): Promise<AccountConfig | null> {
  try {
    const response = await apiFetch(apiUrl('/api/auth/config'), {
      skipAuthRedirect: true,
    })
    return response.ok ? await response.json() : null
  } catch {
    return null
  }
}

export function unifiedLoginHref(returnPath: string): string {
  return `/api/auth/oidc/login?${new URLSearchParams({ next: returnPath })}`
}

// Components observe the authenticated session via useAuthStatus.

export interface AuthStatus {
  enabled: boolean
  authenticated: boolean
  user_id?: string
  username?: string
  /** User-chosen display name; null/absent falls back to the username. */
  display_name?: string | null
  role?: string
  is_admin?: boolean
  /** Avatar marker: "", "icon:<name>:<color>", or "img:<version>". */
  avatar?: string
}

const AUTH_STATUS_CACHE_MS = 5_000
const AUTH_BOUNDARY_KEY = 'deeptutor.authBoundary'
let authGeneration = 0
let boundaryListenerInstalled = false
let authStatusRequest: Promise<AuthStatus | null> | null = null
let cachedAuthStatus: { value: AuthStatus | null; expiresAt: number } | null = null

export function invalidateAuthStatusCache(): void {
  invalidateClientCache('navigation:')
  authGeneration += 1
  authStatusRequest = null
  cachedAuthStatus = null
  updateRecoveryPrincipal(null)
}

/**
 * Listeners (the sidebar account area, the profile link) re-read the status
 * when this fires. The cache is patched first, so the re-read answers with
 * the fresh value immediately instead of waiting out the cache TTL.
 */
export const AUTH_PROFILE_CHANGED_EVENT = 'gradus:auth-profile-changed'

export function patchAuthStatusCache(patch: Partial<AuthStatus>): void {
  if (cachedAuthStatus && cachedAuthStatus.value) {
    cachedAuthStatus = {
      ...cachedAuthStatus,
      value: { ...cachedAuthStatus.value, ...patch },
    }
  }
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(AUTH_PROFILE_CHANGED_EVENT))
  }
}

function broadcastAuthBoundary(): void {
  // Notify other tabs to re-check the server, never convey/trust a principal
  // through shared browser storage. No private recovery records are deleted.
  if (typeof window === 'undefined') return
  try {
    browserStorage.writeRaw('local', AUTH_BOUNDARY_KEY, `${Date.now()}:${Math.random()}`)
  } catch {
    /* Storage may be unavailable; this tab still fails closed. */
  }
}

function listenForAuthBoundary(): void {
  if (boundaryListenerInstalled || typeof window === 'undefined') return
  boundaryListenerInstalled = true
  window.addEventListener('storage', event => {
    if (event.key !== AUTH_BOUNDARY_KEY) return
    invalidateAuthStatusCache()
    void fetchAuthStatus()
  })
}

/**
 * Call the backend to check whether the current session is authenticated.
 * Returns null on network error so callers can decide how to handle it.
 */
export function fetchAuthStatus(): Promise<AuthStatus | null> {
  listenForAuthBoundary()
  if (cachedAuthStatus && cachedAuthStatus.expiresAt > Date.now()) {
    return Promise.resolve(cachedAuthStatus.value)
  }
  if (!authStatusRequest) {
    const generation = authGeneration
    // No answer says nothing about the account: the page must not drop its conversation for it.
    let unreachable = false
    const request = (async () => {
      try {
        const res = await apiFetch(apiUrl('/api/auth/status'))
        unreachable = res.status >= 500
        if (!res.ok) return null
        const status: AuthStatus = await res.json()
        return status
      } catch {
        unreachable = true
        return null
      }
    })()
      .then(status => {
        if (generation !== authGeneration) return null
        if (!unreachable) updateRecoveryPrincipal(status)
        cachedAuthStatus = {
          value: status,
          // Retry unavailable backends quickly; stable answers can be shared
          // across the shell and Settings providers for one navigation.
          expiresAt: Date.now() + (status === null ? 1_000 : AUTH_STATUS_CACHE_MS),
        }
        return status
      })
      .finally(() => {
        if (authStatusRequest === request) authStatusRequest = null
      })
    authStatusRequest = request
  }
  return authStatusRequest
}

/**
 * POST to the logout endpoint to clear the session cookie.
 */
export async function logout(): Promise<{
  continuationUrl?: string
  ssoCookieMayRemain?: boolean
}> {
  invalidateAuthStatusCache()
  updateRecoveryPrincipal({ enabled: true, authenticated: false })
  try {
    const response = await apiFetch(apiUrl('/api/auth/logout'), {
      method: 'POST',
    })
    if (!response.ok) return {}
    const data: components['schemas']['LogoutResponse'] = await response.json()
    const continuation = data.continuation_url
    if (
      typeof continuation === 'string' &&
      /^\/api\/auth\/oidc\/logout\/continue\?state=[A-Za-z0-9_-]+$/.test(continuation)
    ) {
      return { continuationUrl: continuation, ssoCookieMayRemain: true }
    }
    return { ssoCookieMayRemain: data.sso_cookie_may_remain === true }
  } catch {
    // Ignore — we'll redirect regardless
    return {}
  } finally {
    invalidateAuthStatusCache()
    broadcastAuthBoundary()
  }
}
