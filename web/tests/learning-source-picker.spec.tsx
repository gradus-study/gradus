// Modified by the Gradus project, 2026.
import { useState } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { SourcesStep } from '@/components/space/learning/TopicWizardSteps'
import type { SourceCandidate, SourceLibrary } from '@/hooks/useTopicSourceLibrary'
import { initI18n } from '@/i18n/init'

vi.mock('next/navigation', () => ({
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({}),
  usePathname: () => '/learning/mastery',
}))
initI18n('en')
const source = (workspace: string, label: string): SourceCandidate => ({
  key: `${workspace}:chat:1`,
  kind: 'chat',
  sourceId: '1',
  label,
  detail: '',
  available: true,
  content_workspace_id: workspace,
  content_workspace_name: workspace || 'Default workspace',
})
const library: SourceLibrary = {
  knowledgeBases: [],
  chats: [source('', 'Original conversation'), source('Research', 'Research conversation')],
  questionSets: [],
  failures: [],
}
function Picker() {
  const [selected, setSelected] = useState(new Set<string>())
  return (
    <SourcesStep
      library={library}
      loading={false}
      selected={selected}
      onToggle={key => setSelected(previous => new Set([...previous, key]))}
      childLists={{}}
      onExpand={vi.fn()}
    />
  )
}
it('preserves chosen sources while searching', () => {
  window.history.replaceState({}, '', '/learning/mastery?dt_workspace=destination')
  render(<Picker />)
  expect(screen.queryByLabelText('Filter by workspace')).toBeNull()
  expect(screen.queryByRole('tab', { name: /Favorites/ })).toBeNull()
  fireEvent.click(screen.getByRole('tab', { name: /Conversations/ }))
  fireEvent.click(screen.getByRole('button', { name: /Original conversation/ }))
  fireEvent.click(screen.getByRole('button', { name: /Research conversation/ }))
  expect(screen.getByText('2 selected')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Search materials'), { target: { value: 'Original' } })
  expect(screen.queryByRole('button', { name: /Research conversation/ })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: /Original conversation/ })).toHaveAttribute(
    'aria-pressed',
    'true'
  )
  expect(window.location.search).toBe('?dt_workspace=destination')
})
