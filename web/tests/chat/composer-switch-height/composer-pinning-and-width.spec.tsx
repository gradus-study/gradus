// MIT-licensed project file (not derived from DeepTutor sources).
// Composer pinning and width while a chat loads.
import { act, render, screen } from "@testing-library/react";
import { MessageSquare } from "lucide-react";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ChatComposer from "@/components/chat/home/ChatComposer";
import {
  cleanupChatPage,
  goTo,
  isComposerPinned,
  mainComposer,
  openChat,
  saveSession,
  server,
  setupChatPage,
} from "../helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("../helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("../helpers/chat-page-route")).appDynamic());

describe("composer height and switch stability", () => {
  beforeEach(setupChatPage);
  afterEach(cleanupChatPage);

  it("keeps the composer pinned (and not docked) without showing a transcript while loading an existing session or showing a load failure", async () => {
    saveSession("existing-session-1");
    let fail!: () => void;
    server.read = () => new Promise<void>((_, reject) => (fail = () => reject(new Error("boom"))));

    await openChat();
    expect(isComposerPinned()).toBe(false);
    expect(mainComposer().className).toContain("px-6");

    await goTo("existing-session-1");
    expect(isComposerPinned()).toBe(true);
    expect(mainComposer().className).toContain("px-6");
    expect(document.querySelector("[data-chat-scroll-root]")).toBeNull();

    await act(async () => fail());
    // The failure offers to try again; the composer stays where it was.
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(isComposerPinned()).toBe(true);
    expect(mainComposer().className).toContain("max-w-[960px]");
    expect(mainComposer().className).toContain("px-6");
    expect(document.querySelector("[data-chat-scroll-root]")).toBeNull();
  });

  it("gives ChatComposer identical width-related classes and styles in loading (pinned) and loaded (hasMessages) states", async () => {
    const activeCap = {
      value: "",
      label: "Chat",
      description: "Flexible conversation with any tool",
      icon: MessageSquare,
      allowedTools: [],
    };

    const composerRef = createRef<HTMLDivElement>();
    const noopRef = { current: null };
    const dragCounter = { current: 0 };
    const noop = () => {};

    const baseProps = {
      composerRef,
      capMenuRef: noopRef,
      spaceMenuRef: noopRef,
      capBtnRef: noopRef,
      spaceBtnRef: noopRef,
      fileInputRef: noopRef,
      dragCounter,
      dragging: false,
      capMenuOpen: false,
      spaceMenuOpen: false,
      attachments: [],
      attachmentError: null,
      activeCap,
      knowledgeBases: [],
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
      capabilities: [activeCap],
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
    };

    const view = render(
      <ChatComposer {...baseProps} hasMessages={false} pinned={false} />,
    );
    const heroEl = composerRef.current;
    const heroClass = heroEl?.className ?? "";
    expect(heroClass).toContain("max-w-[768px]");
    expect(heroEl?.style.transition).toBe("max-width 650ms cubic-bezier(0.16, 1, 0.3, 1)");

    view.rerender(
      <ChatComposer {...baseProps} hasMessages={false} pinned={true} />,
    );
    const loadingEl = composerRef.current;
    const loadingClass = loadingEl?.className ?? "";
    // Strings, not the element: the same node is updated in place.
    const loadingWidth = loadingEl?.style.width;
    const loadingMaxWidth = loadingEl?.style.maxWidth;
    expect(loadingClass).toContain("max-w-[960px]");
    expect(loadingClass).toContain("w-full");
    expect(loadingClass).toContain("mx-auto");
    expect(loadingClass).toContain("px-6");
    expect(loadingClass).toContain("pb-5");
    expect(loadingClass).toContain("pt-1");
    expect(loadingEl?.style.width).toBe("");
    expect(loadingEl?.style.maxWidth).toBe("");
    expect(loadingEl?.style.transition).toBe("");

    view.rerender(
      <ChatComposer {...baseProps} hasMessages={true} pinned={false} />,
    );
    const loadedEl = composerRef.current;
    expect(loadedEl?.className).toBe(loadingClass);
    expect(loadedEl?.style.width).toBe(loadingWidth);
    expect(loadedEl?.style.maxWidth).toBe(loadingMaxWidth);
    expect(loadedEl?.style.transition).toBe("max-width 650ms cubic-bezier(0.16, 1, 0.3, 1)");

    view.unmount();
  });
});
