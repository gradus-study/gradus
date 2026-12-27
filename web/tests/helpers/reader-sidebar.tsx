// MIT-licensed project file (not derived from DeepTutor sources).

import { createRef, useEffect } from "react";

import { render } from "@testing-library/react";
import { vi } from "vitest";

import SessionViewerPanel, {
  type SessionViewerPanelHandle,
  type SessionViewerPanelProps,
} from "@/components/chat/home/SessionViewerPanel";
import {
  useReaderTabOpener,
  type ReaderTabController,
} from "@/context/ReaderTabContext";
import { buildSessionActivity } from "@/lib/session-activity";
import { initI18n } from "@/i18n/init";

export const SYNTH_BOOK = "synth-lighthouse-notes";
export const REFLOW_LABEL = "Current: reflowed. Click to switch to the original.";
export const ORIGINAL_LABEL = "Current: original. Click to switch to reflowed.";
export const SCROLL_LABEL = "Current: scrolling. Click to switch to one page at a time.";
export const PAGED_LABEL = "Current: one page at a time. Click to switch to scrolling.";

initI18n("en");

export function synthTarget(citedPageId = "synth-p-3") {
  return {
    bookId: SYNTH_BOOK,
    pageId: citedPageId,
    citedPageId,
    source: "synth",
    label: "北岬灯塔养护札记",
  };
}

// Tests that render the reader leave its remaining pages in flight; settle
// them while the tree is still mounted so they land inside act.
export function readerPanel() {
  const ref = createRef<SessionViewerPanelHandle>();
  const props: SessionViewerPanelProps = {
    open: true,
    sessionId: "session-a",
    sessionKey: "session-a",
    activity: buildSessionActivity([]),
    onClose: () => {},
    onAutoOpen: () => {},
  };
  const view = render(<SessionViewerPanel ref={ref} {...props} />);
  return { ref, view, props };
}

export function ReaderHandlerProbe({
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
