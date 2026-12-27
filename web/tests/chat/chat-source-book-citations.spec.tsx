// Modified by the Gradus project, 2026.
// Book citations open the cited page in the reader panel or retain their full-reader destination.
import { beforeEach, describe, expect, it, vi } from "vitest";
import { chatAdapterMock, chatDynamicMock, chatNavigationMock, fixture } from "./helpers/chat-workspace-smoke-mocks";

import AssistantResponse from "@/components/common/AssistantResponse";
import { ReaderTabProvider } from "@/context/ReaderTabContext";
import { readerPageRoute } from "@/lib/learning-routes";
import { encodeReaderBookId } from "@/lib/reader";
import { render, screen } from "@testing-library/react";
import { clickAndKeepDefault } from "./helpers/chat-source-citations";
import { ReaderTabBridge } from "./helpers/chat-workspace-smoke";

vi.mock('@/features/chat/ChatStateAdapter', () => chatAdapterMock(fixture));
vi.mock('next/navigation', async importOriginal => chatNavigationMock(importOriginal, fixture));
vi.mock('next/dynamic', async () => chatDynamicMock(fixture));

describe('ReaderTabBridge book citations', () => {
  // A wide screen is the default; the phone-width cases above stub their own
  // media query, so state this one explicitly.
  beforeEach(() => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
  })

  const target = {
    bookId: encodeReaderBookId('math kb', 'unit/source.pdf'),
    pageId: '12',
    citedPageId: '12',
    label: 'source.pdf',
  }
  const sourceEvents = [
    {
      type: 'sources',
      stage: 'responding',
      metadata: {
        sources: [
          {
            type: 'rag',
            kb_name: 'math kb',
            document_key: 'unit/source.pdf',
            page: 12,
            file_name: 'source.pdf',
          },
        ],
      },
    },
  ] as never

  it('leaves the click to the full reader route while the panel is not mounted', async () => {
    const onOpenPanel = vi.fn()

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: null }}
          onOpenPanel={onOpenPanel}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={sourceEvents}
        />
      </ReaderTabProvider>
    )

    const link = await screen.findByRole('link', { name: '1' })
    expect(link).toHaveAttribute(
      'href',
      readerPageRoute(target.bookId, '12')
    )
    // Nothing opened a side tab, so the marker's own reader route survives.
    expect(clickAndKeepDefault(link)).toBe(true)
    expect(onOpenPanel).not.toHaveBeenCalled()
  })

  it('opens the side reader tab and keeps the conversation in place', async () => {
    const onOpenPanel = vi.fn()
    const panel = { openReaderTab: vi.fn(), openWebTab: vi.fn() }

    render(
      <ReaderTabProvider>
        <ReaderTabBridge
          viewerPanelRef={{ current: panel as never }}
          onOpenPanel={onOpenPanel}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={sourceEvents}
        />
      </ReaderTabProvider>
    )

    const link = await screen.findByRole('link', { name: '1' })
    // The side tab took the click: the browser must not also navigate.
    expect(clickAndKeepDefault(link)).toBe(false)
    expect(panel.openReaderTab).toHaveBeenCalledWith(target)
    expect(onOpenPanel).toHaveBeenCalledTimes(1)
  })
})
