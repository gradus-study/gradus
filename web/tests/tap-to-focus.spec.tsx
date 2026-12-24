// MIT-licensed project file (not derived from DeepTutor sources).

import { cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { TAP_FOCUS_EVENT, useTapToFocus } from "@/hooks/useTapToFocus";

const ua = Object.getOwnPropertyDescriptor(window.navigator, "userAgent");

beforeEach(() => {
  Object.defineProperty(window.navigator, "userAgent", {
    configurable: true,
    value: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15",
  });
  document.body.innerHTML = `
    <div data-tap-focus>
      <div id="pad">
        <div id="field" contenteditable="true"><div id="line">text</div></div>
      </div>
      <button id="send">send</button>
    </div>`;
});

afterEach(() => {
  cleanup();
  if (ua) Object.defineProperty(window.navigator, "userAgent", ua);
  else Reflect.deleteProperty(window.navigator, "userAgent");
  document.documentElement.removeAttribute("data-keyboard");
  document.body.innerHTML = "";
});

function touch(target: Element, type: "touchstart" | "touchend", x = 10, y = 10) {
  const point = { clientX: x, clientY: y, target } as unknown as Touch;
  const event = new TouchEvent(type, {
    bubbles: true,
    cancelable: true,
    touches: type === "touchstart" ? [point] : [],
    changedTouches: [point],
  });
  target.dispatchEvent(event);
  return event;
}

function tap(target: Element, x = 10, y = 10) {
  touch(target, "touchstart", x, y);
  return touch(target, "touchend", x, y);
}

it("focuses the field without scrolling and reports where the finger was", () => {
  renderHook(() => useTapToFocus(true));
  const field = document.getElementById("field")!;
  const focus = vi.spyOn(field, "focus");
  const reported = vi.fn();
  field.addEventListener(TAP_FOCUS_EVENT, (e) => reported((e as CustomEvent).detail));

  const end = tap(document.getElementById("line")!, 12, 34);

  expect(end.defaultPrevented).toBe(true);
  expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  expect(reported).toHaveBeenCalledWith({ x: 12, y: 34, onText: true });
});

it("takes over a tap on the padding around the field without moving the caret", () => {
  renderHook(() => useTapToFocus(true));
  const field = document.getElementById("field")!;
  const reported = vi.fn();
  field.addEventListener(TAP_FOCUS_EVENT, (e) => reported((e as CustomEvent).detail));

  expect(tap(document.getElementById("pad")!).defaultPrevented).toBe(true);
  expect(reported).toHaveBeenCalledWith(expect.objectContaining({ onText: false }));
});

it("leaves a tap on an already focused field native", () => {
  renderHook(() => useTapToFocus(true));
  const field = document.getElementById("field")!;
  field.focus();
  const blur = vi.spyOn(field, "blur");
  expect(tap(document.getElementById("line")!).defaultPrevented).toBe(false);
  expect(blur).not.toHaveBeenCalled();
});

it("releases a field focused by code when no keyboard follows", () => {
  vi.useFakeTimers();
  try {
    renderHook(() => useTapToFocus(true));
    const field = document.getElementById("field")!;
    field.focus();
    vi.advanceTimersByTime(700);
    expect(document.activeElement).not.toBe(field);

    // With the keyboard up the focus stays.
    field.focus();
    document.documentElement.setAttribute("data-keyboard", "open");
    vi.advanceTimersByTime(700);
    expect(document.activeElement).toBe(field);
    document.documentElement.removeAttribute("data-keyboard");
    field.blur();

    // A finger still down elsewhere defers the release until it lifts.
    vi.advanceTimersByTime(1500);
    touch(document.body, "touchstart");
    field.focus();
    vi.advanceTimersByTime(1500);
    expect(document.activeElement).toBe(field);
    touch(document.body, "touchend", 10, 80);
    vi.advanceTimersByTime(700);
    expect(document.activeElement).not.toBe(field);
  } finally {
    vi.useRealTimers();
  }
});

it("keeps focus the user gave or that a hardware keyboard uses", () => {
  vi.useFakeTimers();
  try {
    renderHook(() => useTapToFocus(true));
    const field = document.getElementById("field")!;

    // A click on the composer just before (VoiceOver activates with a click).
    document.getElementById("pad")!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    field.focus();
    vi.advanceTimersByTime(700);
    expect(document.activeElement).toBe(field);
    field.blur();
    vi.advanceTimersByTime(1500);

    // A click on a composer button (a menu that returns focus) is not the user focusing.
    document.getElementById("send")!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    field.focus();
    vi.advanceTimersByTime(700);
    expect(document.activeElement).not.toBe(field);
    vi.advanceTimersByTime(1500);

    // A key pressed with no on-screen keyboard: a hardware keyboard.
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));
    field.focus();
    vi.advanceTimersByTime(700);
    expect(document.activeElement).toBe(field);
  } finally {
    vi.useRealTimers();
  }
});

it("keeps focus on a device with a fine pointer", () => {
  vi.useFakeTimers();
  const media = vi
    .spyOn(window, "matchMedia")
    .mockImplementation(
      (query: string) => ({ matches: query === "(any-pointer: fine)" }) as MediaQueryList,
    );
  try {
    renderHook(() => useTapToFocus(true));
    const field = document.getElementById("field")!;
    field.focus();
    vi.advanceTimersByTime(700);
    expect(document.activeElement).toBe(field);
  } finally {
    media.mockRestore();
    vi.useRealTimers();
  }
});

it("leaves buttons, open keyboards, drags and other platforms native", () => {
  const { unmount } = renderHook(() => useTapToFocus(true));
  expect(tap(document.getElementById("send")!).defaultPrevented).toBe(false);

  document.documentElement.setAttribute("data-keyboard", "open");
  expect(tap(document.getElementById("line")!).defaultPrevented).toBe(false);
  document.documentElement.removeAttribute("data-keyboard");

  const line = document.getElementById("line")!;
  touch(line, "touchstart", 10, 10);
  expect(touch(line, "touchend", 10, 60).defaultPrevented).toBe(false);
  unmount();

  Object.defineProperty(window.navigator, "userAgent", {
    configurable: true,
    value: "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/140 Mobile",
  });
  renderHook(() => useTapToFocus(true));
  expect(tap(line).defaultPrevented).toBe(false);
});
