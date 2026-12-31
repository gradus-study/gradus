'use client'
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/workspaces/WorkspaceNavigation.tsx.

import { Suspense, useEffect } from 'react'
import { usePathname, useSearchParams } from 'next/navigation'
import { scopedUrl } from '@/lib/workspace-scope'

/**
 * Remove retired scope parameters from URLs copied from older clients.
 */
function ScopeCanonicalizer() {
  const pathname = usePathname()
  const query = useSearchParams()
  useEffect(() => {
    window.history.replaceState(
      null,
      '',
      scopedUrl(`${window.location.pathname}${window.location.search}${window.location.hash}`),
    )
  }, [pathname, query])
  return null
}

/** Canonicalize legacy URLs while keeping ordinary navigation unchanged. */
export function LegacyScopeCanonicalizer() {
  return (
    <Suspense>
      <ScopeCanonicalizer />
    </Suspense>
  )
}
