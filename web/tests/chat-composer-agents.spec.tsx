import { createRef, type ComponentProps } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { MessageSquare } from 'lucide-react'
import ChatComposer from '@/components/chat/home/ChatComposer'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}))
vi.mock('@/lib/workspace-drafts', () => ({
  currentWorkspaceDraftLocation: () => ({ workspaceId: '', pathname: '/chat' }),
  readWorkspaceDraft: async () => null,
  saveWorkspaceDraft: async () => undefined,
}))
vi.mock('@/components/chat/home/ComposerInput', () => ({
  ComposerInput: () => null,
}))

it('only offers Agents when connected agents can be selected', () => {
  const noop = () => undefined
  const onSelectAgent = vi.fn()
  const props: ComponentProps<typeof ChatComposer> = {
    composerRef: createRef(),
    capMenuRef: createRef(),
    capBtnRef: createRef(),
    spaceMenuRef: createRef(),
    spaceBtnRef: createRef(),
    dragCounter: { current: 0 },
    dragging: false,
    capMenuOpen: false,
    spaceMenuOpen: false,
    hasMessages: true,
    attachments: [],
    attachmentError: null,
    activeCap: {
      value: '',
      label: 'Chat',
      description: 'Chat',
      icon: MessageSquare,
      allowedTools: [],
    },
    knowledgeBases: [],
    connectedAgents: [],
    onSelectAgent,
    llmOptions: [],
    activeLLMDefault: null,
    llmSelection: null,
    llmOptionsLoading: false,
    llmOptionsError: false,
    selectedHistorySessions: [],
    selectedAgentSessions: [],
    selectedQuestionEntries: [],
    selectedPersona: null,
    selectedKnowledgeBases: [],
    isStreaming: false,
    capabilityNeedsConfig: false,
    capabilityConfigConfirmed: false,
    onRequestConfigConfirm: noop,
    capabilities: [],
    onSetCapMenuOpen: noop,
    onSetSpaceMenuOpen: noop,
    onToggleKB: noop,
    onSelectLLM: noop,
    onSelectHistoryPicker: noop,
    onSelectAgentsPicker: noop,
    onSelectQuestionBankPicker: noop,
    onSelectPersonaPicker: noop,
    onClearPersona: noop,
    onSend: noop,
    onRemoveAttachment: noop,
    onRemoveHistory: noop,
    onRemoveAgent: noop,
    onRemoveQuestion: noop,
    onDragEnter: noop,
    onDragLeave: noop,
    onDragOver: noop,
    onDrop: noop,
    onPaste: noop,
    onAddFiles: noop, onRestoreAttachments: noop,
    onSelectCapability: noop,
    onCancelStreaming: noop,
  }
  const view = render(<ChatComposer {...props} />)
  expect(screen.queryByRole('button', { name: /Agents/ })).not.toBeInTheDocument()
  expect(document.querySelector('.dt-tray-foot')).toBeNull()

  view.rerender(<ChatComposer {...props} connectedAgents={[{ name: 'Codex', kind: 'codex' }]} />)
  fireEvent.click(screen.getByRole('button', { name: /Agents/ }))
  expect(document.querySelector('.dt-tray-foot')).not.toBeNull()
  fireEvent.click(screen.getByRole('option', { name: /Codex/ }))
  expect(onSelectAgent).toHaveBeenCalledWith('Codex')

  view.rerender(<ChatComposer {...props} />)
  expect(screen.queryByRole('button', { name: /Agents/ })).not.toBeInTheDocument()
  expect(document.querySelector('.dt-tray-foot')).toBeNull()
})
