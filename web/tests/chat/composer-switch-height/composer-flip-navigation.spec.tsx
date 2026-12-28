// MIT-licensed project file (not derived from DeepTutor sources).
// Composer layout animation during chat navigation, on the real chat page.
import { act } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  COMPOSER_OPEN_SLIDE_DURATION_MS,
  COMPOSER_SLIDE_EASING,
  clearOpeningChatSession,
} from "@/lib/chat-opening";
import { navigateTask } from "@/lib/workspace-scope";
import {
  cleanupChatPage,
  composerSpacer,
  isComposerPinned,
  mainComposer,
  openChat,
  saveSession,
  setupChatPage,
} from "../helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("../helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("../helpers/chat-page-route")).appDynamic());

/** What the browser does that jsdom does not: motion preference, layout and animation. */
function browser({ reducedMotion }: { reducedMotion: boolean }) {
  vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
    matches: reducedMotion && query === "(prefers-reduced-motion: reduce)",
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
  // The composer sits in the middle of an empty page and at the bottom of a conversation.
  const layout = Element.prototype.getBoundingClientRect;
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (!this.hasAttribute("data-main-composer")) return layout.call(this);
    const top = isComposerPinned() ? 700 : 320;
    return { top, left: 0, right: 800, bottom: top + 120, width: 800, height: 120, x: 0, y: top, toJSON: () => ({}) } as DOMRect;
  });
  const animate = vi.fn(() => ({ cancel: vi.fn(), onfinish: null }));
  Object.defineProperty(HTMLElement.prototype, "animate", { configurable: true, writable: true, value: animate });
  return animate;
}

describe("composer layout while a conversation opens", () => {
  beforeEach(() => {
    setupChatPage();
    saveSession("existing-session-2");
  });
  afterEach(async () => {
    await cleanupChatPage();
    clearOpeningChatSession();
    delete (HTMLElement.prototype as { animate?: unknown }).animate;
  });

  it("switches to bottom layout and runs a 250ms transform-only FLIP animation before route params update when navigating to an existing session", async () => {
    const animate = browser({ reducedMotion: false });
    await openChat();
    expect(isComposerPinned()).toBe(false);
    expect(composerSpacer().style.flexGrow).toBe("1.4");
    expect(mainComposer().nextElementSibling).toBe(composerSpacer());

    // From an address outside the chat, the router is asked to go there; it has not yet when
    // the layout moves.
    await act(async () => window.history.replaceState(null, "", "/notes"));
    const push = vi.fn();
    await act(async () => {
      navigateTask("/chat/existing-session-2", push);
    });

    expect(push).toHaveBeenCalledTimes(1);
    expect(window.location.pathname).toBe("/notes");
    expect(isComposerPinned()).toBe(true);
    expect(composerSpacer().style.transition ?? "").not.toContain("flex-grow");
    expect(animate).toHaveBeenCalledTimes(1);
    const [keyframes, timing] = animate.mock.calls[0] as unknown as [
      Array<Record<string, string>>,
      KeyframeAnimationOptions,
    ];
    expect(keyframes).toHaveLength(2);
    expect(Object.keys(keyframes[0])).toEqual(["transform"]);
    expect(Object.keys(keyframes[1])).toEqual(["transform"]);
    expect(keyframes[0].transform).toMatch(/^translateY\(-\d+(\.\d+)?px\)$/);
    expect(keyframes[1].transform).toBe("translateY(0px)");
    expect(timing).toEqual({
      duration: COMPOSER_OPEN_SLIDE_DURATION_MS,
      easing: COMPOSER_SLIDE_EASING,
    });
  });

  it("skips the FLIP animation when prefers-reduced-motion: reduce is active", async () => {
    const animate = browser({ reducedMotion: true });
    await openChat();
    await act(async () => window.history.replaceState(null, "", "/notes"));

    await act(async () => {
      navigateTask("/chat/existing-session-2", vi.fn());
    });

    expect(isComposerPinned()).toBe(true);
    expect(animate).not.toHaveBeenCalled();
  });
});
