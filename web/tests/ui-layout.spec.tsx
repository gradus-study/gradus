// Modified by the Gradus project, 2026.
import { act, render, screen } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { LayoutSidebarShell } from '@/features/ui-layout/slots'
import { useCapabilityLabel, useUiLayoutLabel } from '@/features/ui-layout/tokens'
import { writeStoredUiLayout } from '@/lib/ui-layout'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))
vi.mock('@/features/ui-layout/classic/ClassicSidebarShell', () => ({ ClassicSidebarShell: () => <nav>classic sidebar</nav> }))
vi.mock('@/components/sidebar/SidebarShell', () => ({ SidebarShell: () => <nav>modern sidebar</nav> }))
vi.mock('@/features/ui-layout/tm/TmSidebarShell', () => ({ TmSidebarShell: () => <nav>gradus sidebar</nav> }))

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-ui-layout')
})

function Labels() {
  const space = useUiLayoutLabel('space')
  const capabilityLabel = useCapabilityLabel()
  return (
    <p>
      {[space, capabilityLabel({ value: '', label: 'Chat' }), capabilityLabel({ value: 'deep_research', label: 'Deep Research' })].join(' / ')}
    </p>
  )
}

it('renders the Gradus UI by default and switches slots and tokens together', async () => {
  render(<><LayoutSidebarShell /><Labels /></>)
  expect(screen.getByText('gradus sidebar')).toBeInTheDocument()
  expect(screen.getByText('navigation.resources / Auto / Deep Research')).toBeInTheDocument()

  act(() => writeStoredUiLayout('modern'))
  // The other layouts' shells load on demand.
  expect(await screen.findByText('modern sidebar')).toBeInTheDocument()
  expect(document.documentElement).toHaveAttribute('data-ui-layout', 'modern')

  act(() => writeStoredUiLayout('classic'))

  expect(await screen.findByText('classic sidebar')).toBeInTheDocument()
  expect(screen.queryByText('modern sidebar')).not.toBeInTheDocument()
  expect(screen.queryByText('gradus sidebar')).not.toBeInTheDocument()
  expect(screen.getByText('Learning Space / Chat / Deep Research')).toBeInTheDocument()
  expect(document.documentElement).toHaveAttribute('data-ui-layout', 'classic')
})
