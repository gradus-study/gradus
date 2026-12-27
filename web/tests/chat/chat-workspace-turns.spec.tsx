// Modified by the Gradus project, 2026.
// Sending, replying, retrying and deleting turns updates the transcript, recovery controls and source tabs.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { chatAdapterMock, chatDynamicMock, chatNavigationMock, fixture } from "./helpers/chat-workspace-smoke-mocks";

import { type ChatState, type MessageItem } from "@/features/chat/ChatStateAdapter";
import type { StreamEvent } from "@/features/chat/model/protocol";
import type { SessionSummary } from "@/lib/session-api";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { applyState, cleanupSmoke, recorded, renderWorkspace, sendFromComposer, setupSmoke, streamEvent, WorkspaceTree } from "./helpers/chat-workspace-smoke";
vi.mock('@/features/chat/ChatStateAdapter', () => chatAdapterMock(fixture));
vi.mock('next/navigation', async importOriginal => chatNavigationMock(importOriginal, fixture));
vi.mock('next/dynamic', async () => chatDynamicMock(fixture));

let sessionThreads: SessionSummary[] = []
Object.defineProperty(fixture, 'sessionThreads', {
  get: () => sessionThreads,
  set: value => { sessionThreads = value },
})

describe('ChatWorkspace smoke', () => {
  beforeEach(setupSmoke);
  afterEach(cleanupSmoke);

  /**
   * A turn paused on an ask_user question (learning or normal mode: the
   * one chat page sends both). What the user types is their answer; if the
   * turn that asked is gone, the text is sent as a new message rather than
   * dropped — the composer has already cleared the box.
   */
  const askUserMessage = (): MessageItem => ({
    id: 1,
    role: 'assistant',
    content: '',
    parentMessageId: null,
    events: [
      {
        type: 'tool_result',
        metadata: {
          tool_call_id: 'call-1',
          tool_metadata: { ask_user: { questions: [{ id: 'q', prompt: 'Which one?' }] } },
        },
      } as unknown as StreamEvent,
    ],
  } as MessageItem)

  it('a reply to an open question goes to the question when the turn accepts it', async () => {
    applyState({ sessionId: 's-ask', messages: [askUserMessage()] })
    fixture.adapter.submitUserReply.mockResolvedValueOnce(true)
    renderWorkspace()
    await sendFromComposer()
    expect(fixture.adapter.submitUserReply).toHaveBeenCalledWith({ text: 'Explain photosynthesis' })
    expect(fixture.adapter.sendMessage).not.toHaveBeenCalled()
  })

  it('a refused reply is sent as a new message, keeping what was typed', async () => {
    applyState({ sessionId: 's-ask', messages: [askUserMessage()] })
    fixture.adapter.submitUserReply.mockResolvedValueOnce(false)
    renderWorkspace()
    await sendFromComposer()
    expect(fixture.adapter.submitUserReply).toHaveBeenCalledWith({ text: 'Explain photosynthesis' })
    await waitFor(() => expect(fixture.adapter.sendMessage).toHaveBeenCalled())
    expect(fixture.adapter.sendMessage.mock.calls[0][0]).toBe('Explain photosynthesis')
  })

  /** Another version waits for an answer; the one on screen is finished. */
  const otherVersionAsks = (isStreaming: boolean): Partial<ChatState> => ({
    sessionId: 's-1',
    messages: [
      { id: 1, role: 'user', content: 'Q', parentMessageId: null },
      { id: 2, role: 'assistant', content: 'A', parentMessageId: 1 },
      { id: 3, role: 'user', content: 'Q again', parentMessageId: null },
      { ...askUserMessage(), id: 4, parentMessageId: 3 },
    ],
    selectedBranches: { null: 1 },
    isStreaming,
    isOtherVersionRunning: true,
  })

  it.each([true, false])('asks a new question below the version on screen (%s)', async isStreaming => {
    applyState(otherVersionAsks(isStreaming))
    renderWorkspace()
    await sendFromComposer()
    expect(fixture.adapter.submitUserReply).not.toHaveBeenCalled()
    expect(fixture.adapter.queueMessage).not.toHaveBeenCalled()
    expect(fixture.adapter.sendMessage.mock.calls[0][0]).toBe('Explain photosynthesis')
    // While another version runs, the version on screen cannot be deleted.
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
  })

  it('a retried turn names the message it replaces, and the send after it does not', async () => {
    applyState({
      sessionId: 's-1',
      messages: [
        { id: 3, role: 'user', content: 'Q2', parentMessageId: 2 },
        { id: 4, role: 'assistant', content: 'A2', parentMessageId: 3 },
      ],
    })
    renderWorkspace()
    const retry = await screen.findByRole('button', { name: 'Retry' })
    fireEvent.click(retry)

    await sendFromComposer()
    await waitFor(() => expect(fixture.adapter.sendMessage).toHaveBeenCalledTimes(1))
    expect(fixture.adapter.sendMessage.mock.calls[0][4]).toEqual({
      parentMessageId: 2,
      editedMessageId: 3,
    })

    await sendFromComposer()
    await waitFor(() => expect(fixture.adapter.sendMessage).toHaveBeenCalledTimes(2))
    expect(fixture.adapter.sendMessage.mock.calls[1][4]).toEqual({})
  })

  it('resumes a saved conversation whose capability is no longer registered as chat', async () => {
    fixture.routeSessionId = 'old-chat'
    applyState({ sessionId: 'old-chat', activeCapability: 'removed-capability', isStreaming: true })
    const view = renderWorkspace()
    expect(fixture.adapter.setCapability).not.toHaveBeenCalled()

    applyState({ isStreaming: false })
    view.rerender(<WorkspaceTree />)
    await waitFor(() => expect(fixture.adapter.setCapability).toHaveBeenCalledWith(null))
  })

  it('renders the empty draft home and bootstraps a new session', async () => {
    const view = renderWorkspace()

    // The draft session is created once on mount (no session id in the URL).
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalledTimes(1))
    expect(fixture.adapter.newSession).toHaveBeenCalledWith({
      workspaceId: null,
    })

    // Empty home: the Gradus wordmark, idle composer; no DeepTutor mark.
    const heading = screen.getByRole('heading', { level: 1 })
    expect(heading).toHaveAccessibleName('Gradus')
    expect(screen.getByRole('button', { name: 'Chat mode: Normal mode' })).toBeInTheDocument()
    // The empty home has no starter row and no message transcript yet.
    expect(screen.queryByTestId('starter-suggestions')).toBeNull()
    expect(document.querySelector('[data-chat-scroll-root]')).toBeNull()

    // Header affordances exist; the conversation's own menu (save, export,
    // organize) waits for there to be a conversation.
    expect(screen.getByRole('button', { name: 'Conversation actions' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Activity' })).toBeEnabled()

    // The active session is published to the app shell for the sidebar.
    expect(fixture.setActiveSessionId).toHaveBeenCalledWith(null)

    // A first send goes through the adapter's sendMessage.
    await sendFromComposer()
    expect(fixture.adapter.sendMessage).toHaveBeenCalledWith(
      'Explain photosynthesis',
      [],
      expect.objectContaining({ _resource_reuse: expect.any(Object) }),
      [],
      {},
      [],
      undefined
    )
    view.unmount()
  })

  it('walks the streaming turn: sent → streaming → done', async () => {
    const view = renderWorkspace()
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalled())

    // The adapter applies the optimistic user row once the turn starts.
    applyState({
      sessionId: 's-1',
      isStreaming: true,
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis', parentMessageId: null },
        { id: 2, role: 'assistant', content: '', parentMessageId: 1, events: [] },
      ],
    })
    await act(async () => view.rerender(<WorkspaceTree />))

    expect(document.querySelector('[data-chat-scroll-root]')).toHaveAttribute('aria-busy', 'true')
    const scroll = document.querySelector('[data-chat-scroll-root]') as HTMLElement
    expect(within(scroll).getByText('Explain photosynthesis')).toBeInTheDocument()

    // Stream deltas land on the assistant row's event log.
    applyState({
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis', parentMessageId: null },
        {
          id: 2,
          role: 'assistant',
          content: 'Plants convert',
          parentMessageId: 1,
          events: [streamEvent('content', 'Plants convert')],
        },
      ],
    })
    await act(async () => view.rerender(<WorkspaceTree />))
    expect(await within(scroll).findByText('Plants convert')).toBeInTheDocument()

    // The turn settles: streaming flags drop on both surfaces.
    applyState({
      isStreaming: false,
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis', parentMessageId: null },
        {
          id: 2,
          role: 'assistant',
          content: 'Plants convert sunlight into sugar.',
          parentMessageId: 1,
          events: [
            streamEvent('content', 'Plants convert'),
            streamEvent('done', '', { metadata: { status: 'completed' } }),
          ],
        },
      ],
    })
    await act(async () => view.rerender(<WorkspaceTree />))
    expect(document.querySelector('[data-chat-scroll-root]')).not.toHaveAttribute('aria-busy')
    expect(await within(scroll).findByText('Plants convert sunlight into sugar.')).toBeInTheDocument()
    // No error banner while the turn is healthy.
    expect(screen.queryByRole('alert')).toBeNull()
    await act(async () => {})
    view.unmount()
  })

  it('shows the submission-failure banner and resends from it', async () => {
    const view = renderWorkspace()
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalled())

    applyState({
      sessionId: 's-1',
      submissionFailed: true,
      lastTurnFailed: true,
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis', parentMessageId: null },
        {
          id: 2,
          role: 'user',
          content: 'Hello offline',
          parentMessageId: 1,
          failedSubmission: true,
        },
      ],
    })
    await act(async () => view.rerender(<WorkspaceTree />))

    const banner = screen.getByRole('alert')
    expect(banner).toHaveAttribute('data-submission-error', 'true')
    expect(banner).toHaveTextContent(
      'This message was not sent. Please send it again.'
    )
    expect(screen.getByText('Hello offline')).toBeInTheDocument()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Resend' }))
    })
    expect(fixture.adapter.resendLastMessage).toHaveBeenCalledTimes(1)

    // The degraded variant (recovered text, lost context) explains itself
    // and offers no resend that would drop the missing context.
    applyState({ submissionNeedsReview: true })
    view.rerender(<WorkspaceTree />)
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Message text was saved, but its attachments or settings could not be restored. Copy it and send again.'
    )
    expect(screen.queryByRole('button', { name: 'Resend' })).toBeNull()
    await act(async () => {})
    view.unmount()
  })

  it('surfaces a retryable failure when the URL session cannot be loaded', async () => {
    fixture.routeSessionId = 's-404'
    fixture.adapter.loadSession.mockRejectedValue(new Error('gone'))
    const view = renderWorkspace()

    // Loading overlay first, then the terminal, retryable failure state.
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(fixture.adapter.loadSession).toHaveBeenCalledWith(
      's-404',
      expect.objectContaining({ revalidate: false })
    )

    fixture.adapter.loadSession.mockResolvedValue([])
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    })
    await waitFor(() => expect(fixture.adapter.loadSession).toHaveBeenCalledTimes(2))
    view.unmount()
  })

  it('clears an open side chat when its thread is detached from a message', async () => {
    sessionThreads = [
      {
        id: 'thread-1',
        session_id: 'thread-1',
        title: 'Why fork returns twice',
        created_at: 1,
        updated_at: 1,
        message_count: 2,
        last_message: '',
        preferences: { tutor_source_message_id: 7 },
      },
    ]
    applyState({
      sessionId: 's-1',
      messages: [
        { id: 7, role: 'user', content: 'Explain photosynthesis' },
      ],
    })
    const view = renderWorkspace()

    const marker = await screen.findByRole('button', { name: 'Tutor threads on this message' })
    fireEvent.click(marker)
    const detach = await screen.findByRole('button', { name: 'Detach from this message' })
    await act(async () => {
      fireEvent.click(detach)
    })

    const patchCall = recorded.find(
      c => c.pathname === '/api/sessions/thread-1/organization' && c.method === 'PATCH',
    )
    expect(patchCall).toBeDefined()
    expect(patchCall!.json()).toEqual({ tutor_source_message_id: null })
    // The tab must forget the anchor too, or its next send would file the
    // thread back under the message the learner just detached.
    expect(fixture.viewer.clearSideChatSource).toHaveBeenCalledWith('thread-1', 7)
    view.unmount()
  })

  it('clears deleted-source tabs after deleting a turn', async () => {
    fixture.adapter.deleteTurn.mockResolvedValue({
      detachedThreadIds: ['thread-1'],
      deletedMessageIds: [1],
    })
    applyState({
      sessionId: 's-1',
      messages: [
        { id: 1, role: 'user', content: 'Explain photosynthesis' },
        { id: 2, role: 'assistant', content: 'Plants convert sunlight.', parentMessageId: 1 },
      ],
    })
    const view = renderWorkspace()

    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    })

    expect(fixture.adapter.deleteTurn).toHaveBeenCalledWith(1)
    // The open tab only forgets the deleted message's anchor; a newer pending
    // selection is preserved by the id comparison inside the panel.
    expect(fixture.viewer.clearSideChatSource).toHaveBeenCalledWith('thread-1', 1)
    view.unmount()
  })
});
