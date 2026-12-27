// Modified by the Gradus project, 2026.
// Conversation navigation preserves the active session, scopes attachments, and exposes header, search and panel controls.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { chatAdapterMock, chatDynamicMock, chatNavigationMock, fixture } from "./helpers/chat-workspace-smoke-mocks";

import * as photoUpload from "@/core/composer/photos";
import { type MessageItem } from "@/features/chat/ChatStateAdapter";
import { jsonResponse } from "@/tests/helpers/boundary";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { waitForComposerEditor } from "../helpers/composer-editor";
import { GRADUS_HEADER_ACTION_LABELS } from "../tm-header-actions";
import { WorkspaceTree, applyState, attachmentNames, cleanupSmoke, pasteFiles, recorded, renderWorkspace, setupSmoke, writeToFixture } from "./helpers/chat-workspace-smoke";
vi.mock('@/features/chat/ChatStateAdapter', () => chatAdapterMock(fixture));
vi.mock('next/navigation', async importOriginal => chatNavigationMock(importOriginal, fixture));
vi.mock('next/dynamic', async () => chatDynamicMock(fixture));

let onKnowledgeList: (() => Response | Promise<Response>) | null = null
let onKnowledgeCheck: ((ref: string) => Response | Promise<Response>) | null = null
let onToolsFetch: (() => Response | Promise<Response>) | null = null
let coursesEnabled = false
// Keep assignments in the scenarios visible to the shared HTTP boundary.
Object.defineProperties(fixture, {
  onKnowledgeList: { get: () => onKnowledgeList, set: value => { onKnowledgeList = value } },
  onKnowledgeCheck: { get: () => onKnowledgeCheck, set: value => { onKnowledgeCheck = value } },
  onToolsFetch: { get: () => onToolsFetch, set: value => { onToolsFetch = value } },
  coursesEnabled: { get: () => coursesEnabled, set: value => { coursesEnabled = value } },
})

describe('ChatWorkspace smoke', () => {
  beforeEach(setupSmoke);
  afterEach(cleanupSmoke);

  it('Gradus header actions: notes · side panel · ⋯ (the set the learning pages share)', async () => {
    renderWorkspace()
    await waitFor(() => expect(fixture.adapter.newSession).toHaveBeenCalled())
    await act(async () => {})
    const actions = document.querySelector('[data-page-actions]')
    const labels = [...(actions?.querySelectorAll('button') ?? [])].map(button => button.getAttribute('aria-label'))
    expect(labels).toEqual(GRADUS_HEADER_ACTION_LABELS)
  })

  it('leaves the photos of a conversation behind when switching to another', async () => {
    const pending: { name: string; finish: () => void }[] = []
    vi.spyOn(photoUpload, 'preparePhoto').mockImplementation(
      file => new Promise(resolve => pending.push({ name: file.name, finish: () => resolve(file) })),
    )
    const preparing = () => document.querySelector('[data-keep-page="true"]') !== null

    applyState({ sessionKey: 'a', sessionId: 'a' })
    fixture.routeSessionId = 'a'
    const view = renderWorkspace()
    await act(async () => {})
    await act(async () => pasteFiles('a1.jpg', 'a2.jpg'))
    expect(preparing()).toBe(true)

    applyState({ sessionKey: 'b', sessionId: 'b' })
    fixture.routeSessionId = 'b'
    await act(async () => view.rerender(<WorkspaceTree />))
    expect(preparing()).toBe(false)

    // The old work ends while the new conversation prepares a photo of its own.
    await act(async () => pasteFiles('b1.jpg'))
    await act(async () => pending[0].finish())
    expect(pending.map(item => item.name)).toEqual(['a1.jpg', 'b1.jpg', 'a2.jpg'])
    expect(preparing()).toBe(true)
    await act(async () => pending[2].finish())
    expect(preparing()).toBe(true)
    await act(async () => pending[1].finish())
    await waitFor(() => expect(attachmentNames()).toEqual(['b1.jpg']))
  })

  it('keeps the libraries and tools it has when asking again fails', async () => {
    onKnowledgeList = () => jsonResponse([{ name: 'calculus' }])
    onToolsFetch = () => jsonResponse({ enabled_optional_tools: ['reason'], tools: [] })
    applyState({ sessionId: 's1', knowledgeBases: ['calculus'] })
    const view = renderWorkspace()
    await waitFor(() => expect(fixture.adapter.setTools).toHaveBeenCalledWith(['reason']))
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
    expect(screen.getByRole('menuitemcheckbox', { name: 'calculus' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))

    applyState({ enabledTools: ['reason'] })
    view.rerender(<WorkspaceTree />)

    const toolsBefore = recorded.filter(c => c.pathname === '/api/tools').length
    onKnowledgeList = () => Promise.reject(new Error('busy'))
    onToolsFetch = () => Promise.reject(new Error('busy'))
    await act(async () => void window.dispatchEvent(new Event('focus')))
    await waitFor(() =>
      expect(recorded.filter(c => c.pathname === '/api/tools').length).toBeGreaterThan(toolsBefore),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
    expect(screen.getByRole('menuitemcheckbox', { name: 'calculus' })).toBeInTheDocument()
    expect(fixture.adapter.setTools.mock.lastCall?.[0]).toEqual(['reason'])
    expect(fixture.adapter.setKBs).not.toHaveBeenCalled()
  })

  it.each([
    ['cannot say', false, ['calculus', 'account:u-2:kb:Notes']],
    ['says that it is gone', true, ['calculus']],
  ])('with a library of another account missing from the list, the server %s', async (_, gone, kept) => {
    const checkedRefs: string[] = []
    onKnowledgeList = () => jsonResponse([{ name: 'calculus' }])
    onKnowledgeCheck = (ref) => {
      checkedRefs.push(ref)
      return jsonResponse({}, gone ? 404 : 200)
    }
    writeToFixture()
    applyState({ sessionId: 's1', knowledgeBases: ['calculus', 'deleted', 'account:u-2:kb:Notes'] })
    const { rerender } = renderWorkspace()
    await act(async () => {})
    await act(async () => rerender(<WorkspaceTree />))
    await act(async () => rerender(<WorkspaceTree />))
    expect(fixture.adapter.state.knowledgeBases).toEqual(kept)
    expect(checkedRefs).toContain('account:u-2:kb:Notes')
    expect(checkedRefs).not.toContain('deleted')
  })

  it('leaves the conversation alone that was opened before the server answered', async () => {
    let answer!: (gone: boolean) => void
    onKnowledgeList = () => jsonResponse([{ name: 'calculus' }])
    onKnowledgeCheck = () =>
      new Promise<Response>(resolve => {
        answer = (gone) => resolve(jsonResponse({}, gone ? 404 : 200))
      })
    writeToFixture()
    applyState({ sessionKey: 'a', sessionId: 'a', knowledgeBases: ['calculus', 'account:u-2:kb:Notes'] })
    renderWorkspace()
    await waitFor(() => expect(answer).toBeTypeOf('function'))
    // The page has not been drawn again yet.
    applyState({ sessionKey: 'b', sessionId: 'b', knowledgeBases: ['algebra'] })
    await act(async () => answer(true))
    expect(fixture.adapter.state.knowledgeBases).toEqual(['algebra'])
    expect(fixture.adapter.configureSession).toHaveBeenCalledWith({ knowledgeBases: ['calculus'] }, 'a')
  })

  it('knows a new conversation by the same key once it is saved', async () => {
    const messages = [{ id: 1, role: 'user' as const, content: 'Why?' }]
    applyState({ sessionKey: 'draft', messages })
    const { rerender } = renderWorkspace()
    await act(async () => {})
    const rowOf = () => {
      const scroll = document.querySelector('[data-chat-scroll-root]') as HTMLElement
      return within(scroll).getByText('Why?').closest('[data-chat-message-id]')
    }
    const draftRow = rowOf()
    expect(draftRow).not.toBeNull()

    applyState({ sessionKey: 's1', sessionId: 's1', boundFromKey: 'draft' })
    await act(async () => rerender(<WorkspaceTree />))
    expect(rowOf()).toBe(draftRow)

    applyState({ sessionKey: 's2', sessionId: 's2', boundFromKey: null })
    await act(async () => rerender(<WorkspaceTree />))
    expect(rowOf()).not.toBe(draftRow)
  })

  it('opens the conversation find bar with Ctrl/Cmd+F and closes it with Escape', async () => {
    applyState({
      sessionId: 's-find',
      messages: [
        {
          id: 1,
          role: 'user',
          content: 'Hello there',
          parentMessageId: null,
        } as MessageItem,
      ],
    })
    renderWorkspace()
    await act(async () => {})

    const findButton = screen.getByRole('button', {
      name: 'Find in this conversation',
    })
    expect(findButton).toHaveAttribute(
      'aria-keyshortcuts',
      'Control+F Meta+F',
    )

    // The shortcut works without clicking into the chat first.
    expect(
      fireEvent.keyDown(window, {
        key: 'f',
        code: 'KeyF',
        ctrlKey: true,
        metaKey: true,
      }),
    ).toBe(false)
    const searchbox = screen.getByRole('searchbox', {
      name: 'Find in this conversation',
    })
    expect(searchbox).toHaveFocus()

    // Focus can leave the bar (e.g. back to prose); the shortcut must return
    // it to the query instead of treating the already-open state as a no-op.
    searchbox.blur()
    expect(searchbox).not.toHaveFocus()
    expect(
      fireEvent.keyDown(window, {
        key: 'f',
        code: 'KeyF',
        ctrlKey: true,
        metaKey: true,
      }),
    ).toBe(false)
    expect(searchbox).toHaveFocus()

    // The header button is the same entry point and must re-focus as well.
    searchbox.blur()
    fireEvent.click(findButton)
    expect(searchbox).toHaveFocus()

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(
      screen.queryByRole('searchbox', { name: 'Find in this conversation' }),
    ).toBeNull()
  })

  it('offers jump to latest as an icon-only button with an accessible label', async () => {
    const viewport = vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(200)
    const content = vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(1000)
    applyState({
      sessionId: 's-jump',
      messages: [
        {
          id: 1,
          role: 'user',
          content: 'Hello there',
          parentMessageId: null,
        } as MessageItem,
      ],
    })
    const view = renderWorkspace()
    await act(async () => {})

    const scroll = document.querySelector('[data-chat-scroll-root]') as HTMLElement
    scroll.scrollTop = 0
    fireEvent.scroll(scroll)

    const jump = await screen.findByRole('button', { name: 'Jump to latest' })
    expect(jump).toHaveAttribute('aria-label', 'Jump to latest')
    // Icon-only: the label lives on the button, not in visible text.
    expect(jump).toHaveTextContent('')

    fireEvent.click(jump)
    expect(
      screen.queryByRole('button', { name: 'Jump to latest' }),
    ).toBeNull()
    view.unmount()
    viewport.mockRestore()
    content.mockRestore()
  })

  it('wires the composer expand to the sidebar Compose tab', async () => {
    renderWorkspace()
    // Expanding before the lazy editor has loaded asks for the Compose tab a second time.
    await waitForComposerEditor()
    const expand = await screen.findByRole('button', { name: 'Expand editor' })

    await act(async () => {
      fireEvent.click(expand)
    })
    expect(fixture.viewer.openComposeTab).toHaveBeenCalledTimes(1)
  })

  it('routes the top-bar panel button through the shared close path', async () => {
    renderWorkspace()
    // Expanding before the lazy editor has loaded asks for the Compose tab a second time.
    await waitForComposerEditor()
    const expand = await screen.findByRole('button', { name: 'Expand editor' })

    await act(async () => {
      fireEvent.click(expand)
    })
    expect(fixture.viewer.openComposeTab).toHaveBeenCalledTimes(1)

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Activity' }))
    })
    // Closing the panel must close the Compose tab too, or the inline
    // composer keeps showing its summary after the panel is gone.
    expect(fixture.viewer.closeComposeTab).toHaveBeenCalledTimes(1)
  })

  it('marks the transcript busy while streaming and announces when the reply ends', async () => {
    applyState({
      sessionId: 's1',
      messages: [{ id: 1, role: 'user', content: 'Hello', parentMessageId: null } as MessageItem],
      isStreaming: true,
    })
    const view = renderWorkspace()
    const scroll = document.querySelector('[data-chat-scroll-root]')
    expect(scroll).toHaveAttribute('aria-busy', 'true')
    const live = document.querySelector('[aria-live="polite"].sr-only')
    expect(live).toHaveTextContent('Generating…')

    applyState({ isStreaming: false })
    view.rerender(<WorkspaceTree />)
    await waitFor(() => expect(live).toHaveTextContent('Reply complete'))
    expect(scroll).not.toHaveAttribute('aria-busy')
  })

  it('the course chip follows the route, and is locked while the adapter still holds the previous conversation', async () => {
    coursesEnabled = true
    fixture.routeSessionId = 'chat-b'
    applyState({ sessionId: 'chat-a' })
    const view = renderWorkspace()
    const lockedChip = await screen.findByRole('button', { name: 'Course: Calculus' })
    expect(lockedChip).toBeDisabled()

    applyState({ sessionId: 'chat-b' })
    view.rerender(<WorkspaceTree />)
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Course: Calculus' })).toBeEnabled(),
    )
    // Leaving the course clears the conversation's course path for its next turn.
    fireEvent.click(screen.getByRole('button', { name: 'Course: Calculus' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'Remove from course' }))
    })
    expect(fixture.adapter.setMasteryPathId).toHaveBeenCalledWith(null)
  })

});
