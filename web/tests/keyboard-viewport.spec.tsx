// MIT-licensed project file (not derived from DeepTutor sources).
import { readFileSync } from "node:fs";
import path from "node:path";
import { render, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import AppShell from "@/components/layout/AppShell";
import { useKeyboardViewport } from "@/hooks/useKeyboardViewport";

const deviceState = { mobile: true };

vi.mock("next/navigation", () => ({ usePathname: () => "/chat" }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/hooks/useDevice", () => ({
  useDevice: () => ({
    device: deviceState.mobile ? "mobile" : "desktop",
    isMobile: deviceState.mobile,
    isTablet: false,
    isDesktop: !deviceState.mobile,
    isCompact: deviceState.mobile,
  }),
}));

type Listener = () => void;

function fakeViewport(height: number) {
  const listeners: Record<string, Listener[]> = {};
  const viewport = {
    height,
    offsetTop: 0,
    scale: 1,
    addEventListener: (type: string, fn: Listener) => {
      (listeners[type] ??= []).push(fn);
    },
    removeEventListener: (type: string, fn: Listener) => {
      listeners[type] = (listeners[type] ?? []).filter((item) => item !== fn);
    },
    fire: (type: string) => listeners[type]?.forEach((fn) => fn()),
  };
  Object.defineProperty(window, "visualViewport", {
    configurable: true,
    value: viewport,
  });
  return viewport;
}

const root = () => document.documentElement;

function installKeyboardCss(): HTMLStyleElement {
  const css = readFileSync(
    path.resolve(process.cwd(), "app/globals.css"),
    "utf8",
  );
  const start = css.indexOf("@media (max-width: 767px)");
  const end = css.indexOf("/* The new-conversation composer", start);
  const raw = start >= 0 && end > start ? css.slice(start, end) : "";
  expect(raw).toContain("@media (max-width: 767px)");
  expect(raw).toContain("position: fixed");
  expect(raw).toContain("transform: translate3d(0, 0, 0)");
  expect(raw).not.toContain("--app-vv-top");
  // jsdom does not evaluate @media queries in getComputedStyle; unwrap the
  // mobile media block so phone-width tests exercise the exact rules from CSS.
  const mediaStart = raw.indexOf("{");
  const mediaEnd = raw.indexOf("html[data-keyboard=\"open\"],");
  const mobileInner = raw.slice(mediaStart + 1, mediaEnd).replace(/\}\s*$/, "");
  const block = `${mobileInner}\n${raw.slice(mediaEnd)}`;
  const style = document.createElement("style");
  style.textContent = block;
  document.head.appendChild(style);
  return style;
}

function setPhoneViewportMetrics(width = 390, height = 800, scrollY = 0) {
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    value: width,
  });
  Object.defineProperty(window, "innerHeight", {
    configurable: true,
    value: height,
  });
  Object.defineProperty(window, "scrollY", {
    configurable: true,
    value: scrollY,
  });
  Object.defineProperty(window, "scrollX", {
    configurable: true,
    value: 0,
  });
}

function dispatchTouch(
  target: Element,
  type: "touchstart" | "touchmove" | "touchend",
  clientY: number,
): Event {
  const event = new Event(type, { bubbles: true, cancelable: true });
  Object.defineProperty(event, "touches", {
    value: type === "touchend" ? [] : [{ clientX: 120, clientY }],
  });
  target.dispatchEvent(event);
  return event;
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  delete (window as { visualViewport?: unknown }).visualViewport;
  setPhoneViewportMetrics(1024, 768, 0);
  root().removeAttribute("data-keyboard");
  root().style.removeProperty("--app-vvh");
  root().style.removeProperty("--app-safe-bottom");
  root().style.removeProperty("overflow");
  document.body.style.removeProperty("overflow");
  document.head.querySelectorAll("style").forEach((el) => el.remove());
  deviceState.mobile = true;
});

it("publishes --app-vvh synchronously without translating offsetTop, locks scroll while open, and clears on close", () => {
  setPhoneViewportMetrics(390, 800, 0);
  const viewport = fakeViewport(800);
  const addSpy = vi.spyOn(document, "addEventListener");
  const removeSpy = vi.spyOn(document, "removeEventListener");

  const { unmount } = renderHook(() => useKeyboardViewport(true));
  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.overflow).toBe("");
  expect(document.body.style.overflow).toBe("");

  viewport.height = 480;
  viewport.offsetTop = 12;
  viewport.fire("resize");

  // Updated synchronously in the same resize frame (no rAF delay) and only
  // writes --app-vvh and --app-safe-bottom (no offsetTop CSS variable).
  expect(root()).toHaveAttribute("data-keyboard", "open");
  expect(root().style.getPropertyValue("--app-vvh")).toBe("480px");
  expect(root().style.getPropertyValue("--app-safe-bottom")).toBe("0.5rem");
  expect(Array.from(root().style).sort()).toEqual([
    "--app-safe-bottom",
    "--app-vvh",
  ]);
  // The page lock is CSS under [data-keyboard="open"]; inline overflow is
  // left alone so Modal's own save/restore of body.style.overflow holds.
  expect(root().style.overflow).toBe("");
  expect(document.body.style.overflow).toBe("");
  expect(addSpy).toHaveBeenCalledWith(
    "touchmove",
    expect.any(Function),
    { passive: false },
  );
  expect(addSpy).toHaveBeenCalledWith("focusin", expect.any(Function));
  expect(addSpy).toHaveBeenCalledWith("focusout", expect.any(Function));

  // Pinch-zoom shrinks visualViewport too, but must not trigger keyboard mode.
  viewport.scale = 1.5;
  viewport.fire("resize");
  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.overflow).toBe("");
  expect(document.body.style.overflow).toBe("");

  // A small change (a collapsing address bar) is not a keyboard.
  viewport.scale = 1;
  viewport.height = 760;
  viewport.fire("resize");
  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.getPropertyValue("--app-vvh")).toBe("");
  expect(removeSpy).toHaveBeenCalledWith("touchmove", expect.any(Function));

  viewport.height = 480;
  viewport.fire("resize");
  expect(root()).toHaveAttribute("data-keyboard", "open");

  unmount();
  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.getPropertyValue("--app-vvh")).toBe("");
  expect(root().style.getPropertyValue("--app-safe-bottom")).toBe("");
  expect(Array.from(root().style)).toEqual([]);
  expect(root().style.overflow).toBe("");
  expect(document.body.style.overflow).toBe("");
  expect(removeSpy).toHaveBeenCalledWith("focusin", expect.any(Function));
  expect(removeSpy).toHaveBeenCalledWith("focusout", expect.any(Function));
});

it("keeps fixed AppShell without transform, pins non-zero window.scrollY to 0 while open, and clears on close", () => {
  setPhoneViewportMetrics(390, 800, 0);
  const viewport = fakeViewport(800);
  const scrollToSpy = vi
    .spyOn(window, "scrollTo")
    .mockImplementation(() => {
      setPhoneViewportMetrics(390, 800, 0);
    });
  installKeyboardCss();

  const { unmount } = render(
    <AppShell sidebar={<nav>Sidebar</nav>}>
      <div data-testid="header">Static header</div>
      <div
        data-testid="messages"
        style={{ overflowY: "auto", height: "300px" }}
      >
        Messages
      </div>
    </AppShell>,
  );

  const shell = document.querySelector("[data-app-shell]") as HTMLElement;
  const header = document.querySelector('[data-testid="header"]') as HTMLElement;
  const messages = document.querySelector('[data-testid="messages"]') as HTMLElement;
  expect(shell).not.toBeNull();
  // Always fixed on phones even before the keyboard opens, with no transform.
  expect(getComputedStyle(shell).position).toBe("fixed");
  expect(getComputedStyle(shell).top).toBe("0px");
  expect(["", "none"]).toContain(getComputedStyle(shell).transform);

  Object.defineProperty(messages, "clientHeight", {
    configurable: true,
    value: 300,
  });
  Object.defineProperty(messages, "scrollHeight", {
    configurable: true,
    value: 1000,
  });
  messages.scrollTop = 100;

  // Step 1: Keyboard opens while iOS temporarily scrolls window (scrollY = 176)
  // and reports offsetTop = 176. Shell stays untransformed and window scroll is
  // pinned back to (0, 0) synchronously.
  setPhoneViewportMetrics(390, 800, 176);
  viewport.height = 560;
  viewport.offsetTop = 176;
  viewport.fire("resize");

  expect(getComputedStyle(shell).position).toBe("fixed");
  expect(getComputedStyle(shell).top).toBe("0px");
  // Open: a zero transform only (verified build), never an offset.
  expect(getComputedStyle(shell).transform).toBe("translate3d(0, 0, 0)");
  expect(Array.from(root().style).sort()).toEqual([
    "--app-safe-bottom",
    "--app-vvh",
  ]);
  expect(root().style.getPropertyValue("--app-vvh")).toBe("560px");
  expect(scrollToSpy).toHaveBeenCalledWith({ top: 0, left: 0, behavior: "instant" });
  expect(window.scrollY).toBe(0);

  // Step 2: While open, any subsequent non-zero window.scrollY on window/viewport
  // scroll or resize is synchronously reset to 0 without overwriting --app-vvh.
  scrollToSpy.mockClear();
  setPhoneViewportMetrics(390, 800, 60);
  window.dispatchEvent(new Event("scroll"));
  expect(scrollToSpy).toHaveBeenCalledWith({ top: 0, left: 0, behavior: "instant" });
  expect(window.scrollY).toBe(0);
  expect(root().style.getPropertyValue("--app-vvh")).toBe("560px");

  scrollToSpy.mockClear();
  setPhoneViewportMetrics(390, 800, 32);
  viewport.height = 480;
  viewport.offsetTop = 176;
  viewport.fire("resize");
  viewport.fire("scroll");

  expect(root().style.getPropertyValue("--app-vvh")).toBe("480px");
  expect(Array.from(root().style).sort()).toEqual([
    "--app-safe-bottom",
    "--app-vvh",
  ]);
  // Open: a zero transform only (verified build), never an offset.
  expect(getComputedStyle(shell).transform).toBe("translate3d(0, 0, 0)");
  expect(scrollToSpy).toHaveBeenCalledWith({ top: 0, left: 0, behavior: "instant" });
  expect(window.scrollY).toBe(0);

  const scrollingEl = document.scrollingElement ?? document.documentElement;
  expect(scrollingEl.scrollHeight).toBeLessThanOrEqual(window.innerHeight);

  // Non-scrollable area: touchmove is prevented so the page cannot be dragged.
  dispatchTouch(header, "touchstart", 200);
  const blockedHeaderMove = dispatchTouch(header, "touchmove", 150);
  expect(blockedHeaderMove.defaultPrevented).toBe(true);
  dispatchTouch(header, "touchend", 150);

  // Scrollable message list mid-scroll: both directions are allowed.
  dispatchTouch(messages, "touchstart", 200);
  const scrollDownMove = dispatchTouch(messages, "touchmove", 160);
  expect(scrollDownMove.defaultPrevented).toBe(false);
  const scrollUpMove = dispatchTouch(messages, "touchmove", 210);
  expect(scrollUpMove.defaultPrevented).toBe(false);
  dispatchTouch(messages, "touchend", 210);

  // Scrollable message list at top edge: pulling down is blocked, pushing up is allowed.
  messages.scrollTop = 0;
  dispatchTouch(messages, "touchstart", 200);
  const atTopPullDown = dispatchTouch(messages, "touchmove", 240);
  expect(atTopPullDown.defaultPrevented).toBe(true);
  const atTopPushUp = dispatchTouch(messages, "touchmove", 180);
  expect(atTopPushUp.defaultPrevented).toBe(false);
  dispatchTouch(messages, "touchend", 180);

  // Scrollable message list at bottom edge: pushing up is blocked, pulling down is allowed.
  messages.scrollTop = 700;
  dispatchTouch(messages, "touchstart", 200);
  const atBottomPushUp = dispatchTouch(messages, "touchmove", 160);
  expect(atBottomPushUp.defaultPrevented).toBe(true);
  const atBottomPullDown = dispatchTouch(messages, "touchmove", 210);
  expect(atBottomPullDown.defaultPrevented).toBe(false);
  dispatchTouch(messages, "touchend", 210);

  // Step 3: Closing the keyboard while window.scrollY was non-zero clears
  // variables in the same frame, resets leftover window scroll, and keeps
  // AppShell fixed without a layout-mode jump.
  scrollToSpy.mockClear();
  setPhoneViewportMetrics(390, 800, 20);
  viewport.height = 720;
  viewport.offsetTop = 0;
  viewport.fire("resize");

  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.getPropertyValue("--app-vvh")).toBe("");
  expect(root().style.getPropertyValue("--app-safe-bottom")).toBe("");
  expect(Array.from(root().style)).toEqual([]);
  expect(getComputedStyle(shell).position).toBe("fixed");
  expect(["", "none"]).toContain(getComputedStyle(shell).transform);
  expect(scrollToSpy).toHaveBeenCalledWith({ top: 0, left: 0, behavior: "instant" });
  expect(window.scrollY).toBe(0);
  expect(root().style.overflow).toBe("");
  expect(document.body.style.overflow).toBe("");

  dispatchTouch(header, "touchstart", 200);
  const afterCloseMove = dispatchTouch(header, "touchmove", 150);
  expect(afterCloseMove.defaultPrevented).toBe(false);
  dispatchTouch(header, "touchend", 150);

  unmount();
});

it("clears synchronously after focusout to a non-editable element and ignores intermediate resizes until focusin", () => {
  vi.useFakeTimers();
  setPhoneViewportMetrics(390, 800, 0);
  const viewport = fakeViewport(800);

  const { unmount } = render(
    <AppShell sidebar={<nav>Sidebar</nav>}>
      <input data-testid="composer" />
      <button type="button" data-testid="action">
        Done
      </button>
    </AppShell>,
  );

  const input = document.querySelector('[data-testid="composer"]') as HTMLInputElement;
  const button = document.querySelector('[data-testid="action"]') as HTMLButtonElement;

  input.focus();
  viewport.height = 480;
  viewport.fire("resize");
  expect(root()).toHaveAttribute("data-keyboard", "open");
  expect(root().style.getPropertyValue("--app-vvh")).toBe("480px");
  expect(root().style.getPropertyValue("--app-safe-bottom")).toBe("0.5rem");

  // Focus leaves to a non-editable button; next macrotask clears keyboard state
  // immediately and prevents touchmove blocking.
  button.focus();
  input.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  vi.advanceTimersByTime(0);

  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.getPropertyValue("--app-vvh")).toBe("");
  expect(root().style.getPropertyValue("--app-safe-bottom")).toBe("");
  dispatchTouch(button, "touchstart", 200);
  expect(dispatchTouch(button, "touchmove", 150).defaultPrevented).toBe(false);
  dispatchTouch(button, "touchend", 150);

  // Intermediate resizes during keyboard slide-down (inset still >= 120) must
  // not re-open keyboard state while latched.
  viewport.height = 560;
  viewport.fire("resize");
  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.getPropertyValue("--app-vvh")).toBe("");

  viewport.height = 640;
  viewport.fire("resize");
  expect(root().hasAttribute("data-keyboard")).toBe(false);

  // Focusing an editable element again clears the closing latch so the next
  // keyboard resize opens normally.
  input.focus();
  input.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
  viewport.height = 480;
  viewport.fire("resize");
  expect(root()).toHaveAttribute("data-keyboard", "open");
  expect(root().style.getPropertyValue("--app-vvh")).toBe("480px");

  unmount();
});

it("re-reads the viewport on focusin when the keyboard stayed up through a latched focusout", () => {
  vi.useFakeTimers();
  setPhoneViewportMetrics(390, 800, 0);
  const viewport = fakeViewport(800);

  const { unmount } = render(
    <AppShell sidebar={<nav>Sidebar</nav>}>
      <input data-testid="composer" />
      <button type="button" data-testid="send">
        Send
      </button>
    </AppShell>,
  );

  const input = document.querySelector('[data-testid="composer"]') as HTMLInputElement;
  const button = document.querySelector('[data-testid="send"]') as HTMLButtonElement;

  input.focus();
  viewport.height = 480;
  viewport.fire("resize");
  expect(root().style.getPropertyValue("--app-vvh")).toBe("480px");

  // Focus briefly goes to a button (keyboard stays up, no resize follows).
  button.focus();
  input.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  vi.advanceTimersByTime(0);
  expect(root().hasAttribute("data-keyboard")).toBe(false);

  // A script refocuses the composer; the viewport is still keyboard-sized and
  // no resize event arrives, so focusin itself must restore the layout.
  input.focus();
  input.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
  expect(root()).toHaveAttribute("data-keyboard", "open");
  expect(root().style.getPropertyValue("--app-vvh")).toBe("480px");

  unmount();
});

it("keeps keyboard state open when focus moves between editable elements", () => {
  vi.useFakeTimers();
  setPhoneViewportMetrics(390, 800, 0);
  const viewport = fakeViewport(800);

  const { unmount } = render(
    <AppShell sidebar={<nav>Sidebar</nav>}>
      <input data-testid="input-a" />
      <textarea data-testid="textarea-b" />
      <div data-testid="editor-c" contentEditable tabIndex={0} />
    </AppShell>,
  );

  const inputA = document.querySelector('[data-testid="input-a"]') as HTMLInputElement;
  const textareaB = document.querySelector('[data-testid="textarea-b"]') as HTMLTextAreaElement;
  const editorC = document.querySelector('[data-testid="editor-c"]') as HTMLElement;

  inputA.focus();
  viewport.height = 480;
  viewport.fire("resize");
  expect(root()).toHaveAttribute("data-keyboard", "open");

  // input -> textarea
  inputA.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  textareaB.focus();
  textareaB.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
  vi.advanceTimersByTime(0);

  expect(root()).toHaveAttribute("data-keyboard", "open");
  expect(root().style.getPropertyValue("--app-vvh")).toBe("480px");
  expect(root().style.getPropertyValue("--app-safe-bottom")).toBe("0.5rem");

  // textarea -> contenteditable
  textareaB.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  editorC.focus();
  editorC.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
  vi.advanceTimersByTime(0);

  expect(root()).toHaveAttribute("data-keyboard", "open");
  expect(root().style.getPropertyValue("--app-vvh")).toBe("480px");

  // Leaving to document.body (non-editable) clears immediately on next macrotask.
  editorC.blur();
  editorC.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  vi.advanceTimersByTime(0);

  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.getPropertyValue("--app-vvh")).toBe("");

  unmount();
});

it("does nothing when disabled", () => {
  setPhoneViewportMetrics(390, 800, 0);
  fakeViewport(400);
  renderHook(() => useKeyboardViewport(false));
  expect(root().hasAttribute("data-keyboard")).toBe(false);
  expect(root().style.overflow).toBe("");
});
