// Modified by the Gradus project, 2026.
'use client'

import { Suspense, useCallback, useEffect, useState } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import { useTranslation } from 'react-i18next'
import { Wordmark } from '@/components/layout/Wordmark'
import { fetchAuthStatus, fetchAccountConfig, unifiedLoginHref } from '@/lib/auth'
import { inheritLoginHash, normalizeInternalReturnPath } from '@/core/account/return-url'
import { browserStorage, defineStorageKey } from '@/shared/storage'

// If the browser does not keep the session, signing in leads straight back here.
// After a few such rounds the page waits for a click, so that the two do not loop.
const LOOP_WINDOW_MS = 15_000
const MAX_REDIRECTS = 3
const redirectsKey = defineStorageKey<number[]>({
  name: 'login.redirects',
  scope: 'session',
  version: 1,
  fallback: [],
  validate: (value): value is number[] =>
    Array.isArray(value) && value.every(time => typeof time === 'number'),
})

/** Whether to go on to the sign-in by itself; counts the visit if so. */
function mayRedirect(): boolean {
  const recent = browserStorage
    .read(redirectsKey)
    .filter(time => Date.now() - time < LOOP_WINDOW_MS)
  // Rounds that cannot be counted could go on forever.
  return recent.length < MAX_REDIRECTS && browserStorage.write(redirectsKey, [...recent, Date.now()])
}

function LoginPageContent() {
  const { t } = useTranslation()
  const router = useRouter()
  const searchParams = useSearchParams()
  const next = normalizeInternalReturnPath(searchParams.get('next'))
  const resolvedNext = useCallback(
    () => inheritLoginHash(next, typeof window === 'undefined' ? '' : window.location.hash),
    [next]
  )

  // The unified account may still be signed in after a sign-out here, and would
  // sign the same person straight back in.
  const ssoMayRemain = searchParams.get('sso') === 'may_remain'
  const [view, setView] = useState<'waiting' | 'sign-in' | 'unavailable'>('waiting')

  useEffect(() => {
    let left = false
    void Promise.all([fetchAuthStatus(), fetchAccountConfig()]).then(([status, config]) => {
      if (left) return
      if (status?.authenticated) router.replace(resolvedNext())
      else if (!config?.oidc_enabled) setView('unavailable')
      else if (!status || ssoMayRemain || !mayRedirect()) setView('sign-in')
      // Replaced, not pushed: Back must not land here and be sent off again.
      else window.location.replace(unifiedLoginHref(resolvedNext()))
    })
    return () => {
      left = true
    }
  }, [router, resolvedNext, ssoMayRemain])

  return (
    <div className="w-full max-w-sm">
      {/* Logo / Title */}
      <div className="text-center mb-8">
        <h1>
          <Wordmark className="text-4xl" />
        </h1>
        {view === 'waiting' && (
          <p role="status" className="mt-3 text-sm text-[var(--muted-foreground)]">
            {t('Loading sign in...')}
          </p>
        )}
      </div>

      {view !== 'waiting' && (
        <div className="bg-[var(--card)] border border-[var(--border)] rounded-2xl shadow-sm px-8 py-8">
          {view === 'unavailable' ? (
            <>
              <p role="status" className="text-sm text-[var(--muted-foreground)]">
                {t('auth.configUnavailable')}
              </p>
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="mt-4 text-sm text-[var(--primary)]"
              >
                {t('Retry')}
              </button>
            </>
          ) : (
            <>
              {ssoMayRemain && (
                <p role="status" className="mb-4 text-sm text-[var(--muted-foreground)]">
                  {t('auth.ssoMayRemain')}
                </p>
              )}
              <a
                href={unifiedLoginHref(resolvedNext())}
                className="block w-full rounded-lg bg-[var(--primary)] px-4 py-2.5 text-center text-sm font-medium text-[var(--primary-foreground)] hover:bg-[var(--primary-hover)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--primary)]"
              >
                {t('auth.unifiedSignIn')}
              </a>
            </>
          )}
        </div>
      )}
    </div>
  )
}

export default function LoginPage() {
  const { t } = useTranslation()
  return (
    <Suspense
      fallback={
        <div className="w-full max-w-sm text-center text-sm text-[var(--muted-foreground)]">
          {t('Loading sign in...')}
        </div>
      }
    >
      <LoginPageContent />
    </Suspense>
  )
}
