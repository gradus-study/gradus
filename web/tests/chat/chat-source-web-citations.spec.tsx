// Modified by the Gradus project, 2026.
// Web citations open source tabs when a panel is available and retain browser navigation otherwise.
import { describe, expect, it, vi } from "vitest";
import { chatAdapterMock, chatDynamicMock, chatNavigationMock, fixture } from "./helpers/chat-workspace-smoke-mocks";

import { ReaderTabProvider, type ReaderTabController } from "@/context/ReaderTabContext";
import { readerPageRoute } from "@/lib/learning-routes";
import { encodeReaderBookId } from "@/lib/reader";
import { act, render } from "@testing-library/react";
import { ReaderTabBridge, ReaderTabControllerProbe } from "./helpers/chat-workspace-smoke";
vi.mock('@/features/chat/ChatStateAdapter', () => chatAdapterMock(fixture));
vi.mock('next/navigation', async importOriginal => chatNavigationMock(importOriginal, fixture));
vi.mock('next/dynamic', async () => chatDynamicMock(fixture));

describe('ReaderTabBridge web citations', () => {
  it('declines the URL while the viewer panel has not mounted', () => {
    const onOpenPanel = vi.fn()
    let controller: ReaderTabController | null = null

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: null }}
          onOpenPanel={onOpenPanel}
        />
        <ReaderTabControllerProbe
          onReady={(next) => {
            controller = next
          }}
        />
      </ReaderTabProvider>
    )

    expect(controller).not.toBeNull()
    // False keeps the citation link's own destination, so the browser opens
    // the source instead of a panel that has no tab to put it in.
    expect(controller!.openWeb('https://example.com/paper')).toBe(false)
    expect(onOpenPanel).not.toHaveBeenCalled()
  })

  it('opens a web source in the panel on a narrow screen', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(max-width: 767px)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
    const onOpenPanel = vi.fn()
    const panel = { openWebTab: vi.fn(), openReaderTab: vi.fn() }
    let controller: ReaderTabController | null = null

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: panel as never }}
          onOpenPanel={onOpenPanel}
        />
        <ReaderTabControllerProbe
          onReady={(next) => {
            controller = next
          }}
        />
      </ReaderTabProvider>
    )

    // The panel covers the conversation on a phone, so the web tab still
    // opens there instead of leaving the chat for the browser.
    expect(controller!.openWeb('https://example.com/paper')).toBe(true)
    expect(onOpenPanel).toHaveBeenCalledTimes(1)
    expect(panel.openWebTab).toHaveBeenCalledWith('https://example.com/paper')
  })

  it('navigates to the full-screen reader on a narrow screen', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(max-width: 767px)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    const onOpenPanel = vi.fn()
    const panel = { openWebTab: vi.fn(), openReaderTab: vi.fn() }
    let controller: ReaderTabController | null = null
    const target = {
      bookId: encodeReaderBookId('math kb', 'unit/source.pdf'),
      pageId: '12',
      citedPageId: '13',
      label: 'source.pdf',
    }

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: panel as never }}
          onOpenPanel={onOpenPanel}
        />
        <ReaderTabControllerProbe
          onReady={(next) => {
            controller = next
          }}
        />
      </ReaderTabProvider>
    )

    act(() => controller!.open(target))
    // A 440px side column has nowhere to sit on a phone: the click goes to
    // the reader's own route, and no panel is opened.
    expect(assign).toHaveBeenCalledWith(
      readerPageRoute(target.bookId, '13')
    )
    expect(onOpenPanel).not.toHaveBeenCalled()
    expect(panel.openReaderTab).not.toHaveBeenCalled()
  })
})

/**
 * Clicks a link and reports whether its default survived. The window listener
 * runs after the renderer's handler, and stops jsdom from actually navigating.
 */
