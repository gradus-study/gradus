// Modified by the Gradus project, 2026.
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { MessageSquare, Microscope } from 'lucide-react'
import { initI18n } from '@/i18n/init'
import PageCustomizeDialog from '@/components/customization/PageCustomizeDialog'
import { DEFAULT_PAGE_CUSTOMIZATION, type PageCustomization } from '@/lib/page-customization'
import NewLearningPage from '@/components/learning/NewLearningPage'

initI18n('en')
const harness = vi.hoisted(() => ({
  save: vi.fn(),
  value: null as PageCustomization | null,
  navigate: vi.fn(),
  available: vi.fn(),
}))
vi.mock('@/context/PageCustomizationContext', () => ({
  usePageCustomization: () => ({
    value: harness.value,
    save: harness.save,
    loading: false,
    error: false,
  }),
}))
vi.mock('@/lib/api', () => ({
  apiUrl: (url: string) => url,
  apiFetch: vi.fn(async () => ({
    ok: true,
    json: async () => ({ suggestions: [], stale: false, status: 'no-material' }),
  })),
}))
vi.mock('@/components/customization/PageCustomizeButton', () => ({
  PageCustomizeButton: () => <button>Customize page</button>,
}))
vi.mock('@/hooks/useAuthStatus', () => ({
  useAuthStatus: () => ({
    loading: false,
  }),
}))
vi.mock('@/hooks/useModules', () => ({
  useModules: () => ({ modules: [], available: harness.available, error: false }),
}))
vi.mock('next/navigation', () => ({
  usePathname: () => '/learning/new',
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}))
vi.mock('@/core/workspace', () => ({
  activeWorkspaceId: () => 'workspace-a',
  scopedUrl: (url: string) => url,
}))
vi.mock('@/lib/workspace-scope', () => ({
  activeWorkspaceId: () => 'workspace-a',
  scopedUrl: (url: string) => url,
  navigateTask: harness.navigate,
}))
const capabilities = [
  { value: '', label: 'Chat', description: 'Chat', icon: MessageSquare, allowedTools: [] },
  {
    value: 'deep_research',
    label: 'Research',
    description: 'Research',
    icon: Microscope,
    allowedTools: [],
  },
]
beforeEach(() => {
  harness.value = structuredClone(DEFAULT_PAGE_CUSTOMIZATION)
  harness.save.mockResolvedValue(undefined)
  harness.available.mockReturnValue(true)
})
function dialog(close = vi.fn()) {
  return render(
    <PageCustomizeDialog
      page="chat"
      initial={harness.value!}
      capabilities={capabilities}
      onClose={close}
    />
  )
}

it('saves selected controls and modes without changing core chat', async () => {
  const close = vi.fn()
  dialog(close)
  expect(screen.queryByRole('switch', { name: /^Chat/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('switch', { name: /Research/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Input tools' }))
  fireEvent.click(screen.getByRole('switch', { name: 'Voice input' }))
  fireEvent.click(screen.getByRole('switch', { name: 'MCP connectors' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(close).toHaveBeenCalled())
  expect(harness.save).toHaveBeenCalledWith(
    'chat',
    expect.objectContaining({
      hidden_modes: ['deep_research'],
      controls: expect.objectContaining({ voice: false, mcp: false, skills: true }),
    })
  )
})
it('keeps the draft on save failure and does not save on cancel', async () => {
  const close = vi.fn()
  harness.save.mockRejectedValueOnce(new Error('offline'))
  dialog(close)
  fireEvent.click(screen.getByRole('button', { name: 'Input tools' }))
  fireEvent.click(screen.getByRole('switch', { name: 'Voice input' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await screen.findByRole('alert')
  expect(screen.getByRole('switch', { name: 'Voice input' })).not.toBeChecked()
  expect(close).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(close).toHaveBeenCalledOnce()
  expect(harness.save).toHaveBeenCalledOnce()
})
it('shows only selected learning methods that modules and account policy allow', () => {
  harness.value!.learning.hidden_features = ['mastery']
  harness.available.mockImplementation((path: string) => !path.includes('books'))
  render(<NewLearningPage />)
  expect(screen.queryByRole('button', { name: /Course/ })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /^Books/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /^Practice/ }))
  expect(harness.navigate).toHaveBeenCalledWith('/learning/practice?create=1', expect.any(Function))
})
it('offers a new learning conversation card that opens the chat page in learning mode', () => {
  render(<NewLearningPage />)
  fireEvent.click(screen.getByRole('button', { name: /^New learning conversation/ }))
  expect(harness.navigate).toHaveBeenCalledWith('/chat?mode=learning', expect.any(Function))
})
it('leaves a way to restore choices when every learning method is hidden', () => {
  harness.value!.learning.hidden_features = ['books', 'mastery', 'practice']
  render(<NewLearningPage />)
  expect(screen.getByText('Make room for your next learning goal')).toBeInTheDocument()
  expect(screen.getAllByRole('button', { name: 'Customize page' })).toHaveLength(2)
})
