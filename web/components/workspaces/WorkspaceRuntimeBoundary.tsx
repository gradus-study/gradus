// Modified by the Gradus project, 2026.
'use client'

import { Fragment, type ReactNode } from 'react'
import { useActiveWorkspaceId } from '@/hooks/useActiveWorkspaceId'

/** Reset content state even for query-only navigation and browser back/forward. */
export function WorkspaceRuntimeBoundary({ children }: { children: ReactNode }) {
  const workspaceId = useActiveWorkspaceId()
  return <Fragment key={workspaceId}>{children}</Fragment>
}
