// MIT-licensed project file (not derived from DeepTutor sources).
import type { ReactNode } from 'react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

const pass = ({ children }: { children?: ReactNode }) => <>{children}</>
vi.mock('@/context/PageCustomizationContext', () => ({ PageCustomizationProvider: pass }))
vi.mock('@/components/access/CapabilityAccessContext', () => ({ CapabilityAccessProvider: pass }))
vi.mock('@/components/access/CapabilityGate', () => ({ default: pass }))
vi.mock('@/components/workspaces/WorkspaceRuntimeBoundary', () => ({ WorkspaceRuntimeBoundary: pass }))
vi.mock('@/features/chat', () => ({ ChatRuntimeProvider: pass }))
vi.mock('@/features/ui-layout/slots', () => ({ LayoutPageBar: () => null }))
vi.mock('@/components/sidebar/WorkspaceSidebar', () => ({ default: () => <nav>sidebar</nav> }))
vi.mock('@/components/layout/AppShell', () => ({
  default: ({ sidebar, children }: { sidebar: ReactNode; children: ReactNode }) => (
    <div>{sidebar}<main>{children}</main></div>
  ),
}))

afterEach(cleanup)

it('renders the page inside the shell with no calendar or task board runtime', async () => {
  const { default: WorkspaceLayout } = await import('@/app/(workspace)/layout')
  render(<WorkspaceLayout><p>page body</p></WorkspaceLayout>)
  expect(screen.getByRole('main')).toHaveTextContent('page body')
  expect(screen.getByText('sidebar')).toBeInTheDocument()
})
