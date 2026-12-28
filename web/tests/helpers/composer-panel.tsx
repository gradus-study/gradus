// MIT-licensed project file (not derived from DeepTutor sources).
// The composer beside the sidebar, and the Compose tab in it, for editor panel tests.

import { createRef, useState, type RefObject } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, vi } from "vitest";

import { ComposerInput } from "@/components/chat/home/ComposerInput";
import SessionViewerPanel, {
  type SessionViewerPanelHandle,
} from "@/components/chat/home/SessionViewerPanel";
import {
  noComposeTab,
  type ComposeTabState,
} from "@/components/chat/home/ComposeTabContext";
import { buildSessionActivity } from "@/lib/session-activity";

import { waitForEditor } from "./composer-editor";

interface HarnessProps {
  sessionKey?: string;
  onSend?: (content: string) => void;
  onOpenComposeTabRequest?: () => void;
  defaultWidth?: number;
  attachments?: number;
  viewerRef: RefObject<SessionViewerPanelHandle | null>;
}

/**
 * The real composer beside the real sidebar, wired the way ChatWorkspace
 * wires them: the sidebar reports the Compose tab (exists, owner, visible)
 * and hands the composer the tab body to portal into.
 */
export function Harness({
  sessionKey = "conv-a",
  onSend = vi.fn(),
  onOpenComposeTabRequest,
  defaultWidth,
  attachments = 0,
  viewerRef,
}: HarnessProps) {
  const [open, setOpen] = useState(false);
  const [composeTab, setComposeTab] = useState<ComposeTabState>(noComposeTab);
  const [host, setHost] = useState<HTMLDivElement | null>(null);
  const openComposeTab = () => {
    onOpenComposeTabRequest?.();
    setOpen(true);
    viewerRef.current?.openComposeTab();
  };
  const closeComposeTab = () => {
    viewerRef.current?.closeComposeTab();
  };
  /** The same path ChatWorkspace's top-bar toggle, Escape, the close button
   *  and the phone back gesture all take. */
  const closeViewerPanel = () => {
    viewerRef.current?.closeComposeTab();
    setOpen(false);
  };

  return (
    <>
      <button
        type="button"
        data-testid="topbar-activity"
        onClick={() => (open ? closeViewerPanel() : setOpen(true))}
      >
        Activity
      </button>
      <ComposerInput
        textareaRef={createRef<HTMLElement>()}
        canSendEmpty={attachments > 0}
        onSend={onSend}
        onInputChange={vi.fn()}
        onPaste={vi.fn()}
        selectedCounts={{
          attachments,
          knowledge: 0,
          chatHistory: 0,
          myAgents: 0,


          questionBank: 0,
          persona: 0,
        }}
        knowledgeAvailable={false}
        personaAvailable={false}
        onSelectAttach={vi.fn()}

        onSelectHistoryPicker={vi.fn()}
        onSelectQuestionBankPicker={vi.fn()}
        onSelectPersonaPicker={vi.fn()}
        draftSessionId={sessionKey}
        composeTab={composeTab}
        composeTabHost={host}
        onOpenComposeTab={openComposeTab}
        onCloseComposeTab={closeComposeTab}
        onCloseComposePanel={closeViewerPanel}
      />
      <SessionViewerPanel
        ref={viewerRef}
        open={open}
        sessionId={sessionKey}
        sessionKey={sessionKey}
        defaultWidth={defaultWidth}
        activity={buildSessionActivity([])}
        onClose={closeViewerPanel}
        onAutoOpen={() => setOpen(true)}
        onComposeTabStateChange={setComposeTab}
        composeTabHostRef={setHost}
      />
    </>
  );
}

export function renderHarness(props: Partial<HarnessProps> = {}) {
  const viewerRef = createRef<SessionViewerPanelHandle>();
  const view = render(<Harness viewerRef={viewerRef} {...props} />);
  return { viewerRef, ...view };
}

export async function expand() {
  fireEvent.click(await screen.findByRole("button", { name: "Expand editor" }));
}

export async function composeTabButton() {
  const panel = await screen.findByRole("dialog", { name: "Viewer panel" });
  return within(panel).findByRole("button", { name: "Compose" });
}

export async function composeEditor() {
  const host = await waitFor(() => {
    const node = document.querySelector("[data-compose-tab-host]");
    expect(node).not.toBeNull();
    return node as HTMLElement;
  });
  const input = await within(host).findByRole("textbox", {}, { timeout: 5000 });
  await waitForEditor(input);
  return input;
}
