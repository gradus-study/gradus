// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, createEvent, fireEvent } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, vi } from "vitest";

import {
  useReaderTabOpener,
  type ReaderTabController,
} from "@/context/ReaderTabContext";
import { initI18n } from "@/i18n/init";
import { encodeReaderBookId, type ReaderTabTarget } from "@/lib/reader";

initI18n("en");

export function ControllerProbe({
  onReady,
}: {
  onReady: (controller: ReaderTabController) => void;
}) {
  const controller = useReaderTabOpener();
  useEffect(() => {
    if (controller) onReady(controller);
  }, [controller, onReady]);
  return null;
}

export function webSourcesEvent() {
  return [
    {
      type: "sources",
      stage: "responding",
      metadata: {
        sources: [
          {
            type: "web",
            url: "https://example.com/paper",
            title: "Web paper",
          },
        ],
      },
    },
  ] as never;
}

export function bookSourcesEvent() {
  return [
    {
      type: "sources",
      stage: "responding",
      metadata: {
        sources: [
          {
            type: "rag",
            kb_name: "math kb",
            document_id: "doc-synthetic-source",
            page: 12,
            file_name: "source.pdf",
          },
        ],
      },
    },
  ] as never;
}

export function mixedSourcesEvent() {
  return [
    {
      type: "sources",
      stage: "responding",
      metadata: {
        sources: [
          { type: "web", url: "https://example.com/paper", title: "Web paper" },
          {
            type: "rag",
            kb_name: "math kb",
            document_id: "doc-synthetic-source",
            page: 12,
            file_name: "source.pdf",
          },
        ],
      },
    },
  ] as never;
}

export const bookTarget: ReaderTabTarget = {
  bookId: encodeReaderBookId(
    "math kb",
    "doc-synthetic-source",
    "doc-synthetic-source",
  ),
  pageId: "12",
  citedPageId: "12",
  label: "source.pdf",
};

/**
 * Clicks an anchor and reports whether the browser default survived. The
 * window listener runs after the renderer's handler and stops jsdom from
 * actually navigating, which would otherwise log a "not implemented" error.
 */
export function clickAndKeepDefault(
  link: HTMLElement,
  init: MouseEventInit = {},
): boolean {
  let prevented = true;
  const stopNavigation = (event: Event) => {
    prevented = (event as MouseEvent).defaultPrevented;
    event.preventDefault();
  };
  window.addEventListener("click", stopNavigation);
  try {
    fireEvent(link, createEvent.click(link, init));
  } finally {
    window.removeEventListener("click", stopNavigation);
  }
  return !prevented;
}

// jsdom does not implement smooth scrolling.
const originalScrollIntoView = Object.getOwnPropertyDescriptor(
  Element.prototype,
  "scrollIntoView",
);

beforeEach(() => {
  Object.defineProperty(Element.prototype, "scrollIntoView", {
    configurable: true,
    writable: true,
    value: vi.fn(),
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  if (originalScrollIntoView) {
    Object.defineProperty(
      Element.prototype,
      "scrollIntoView",
      originalScrollIntoView,
    );
  } else {
    delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
  }
});

export function sourcesEvent(rows: unknown[]) {
  return {
    type: "sources",
    stage: "responding",
    metadata: { sources: rows },
  };
}
