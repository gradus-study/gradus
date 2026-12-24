// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { initI18n } from "@/i18n/init";
import ShortcutHelpDialog from "@/components/common/ShortcutHelpDialog";
import { useShortcutHelpHotkey } from "@/hooks/useShortcutHelpHotkey";
import {
  handleShortcutHelpKey,
  isEditableKeyboardTarget,
} from "@/lib/shortcut-help";

initI18n("en");

// The settings shell binds the hotkey itself; the workspace shells route
// through the same matcher from their existing listener.
function Harness() {
  useShortcutHelpHotkey();
  return <input aria-label="note" />;
}

describe("the app-wide shortcut help dialog", () => {
  it("opens with ?, closes with Esc, and prints one kbd per combo", async () => {
    const { container } = render(
      <>
        <Harness />
        <ShortcutHelpDialog />
      </>,
    );
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.keyDown(window, { key: "?" });
    const dialog = await screen.findByRole("dialog", {
      name: "Keyboard shortcuts",
    });
    const combos = Array.from(container.querySelectorAll("kbd")).map(
      (node) => node.textContent,
    );
    expect(combos).toEqual([
      "Ctrl / ⌘ K",
      "Ctrl / ⌘ F",
      "Ctrl / ⌘ ⇧ O",
      "Enter",
      "Shift Enter",
      "Esc",
    ]);
    expect(within(dialog).getByText("Search")).toBeTruthy();

    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("opens with Ctrl+/ and with ⌘+/", async () => {
    render(
      <>
        <Harness />
        <ShortcutHelpDialog />
      </>,
    );
    fireEvent.keyDown(window, { key: "/", ctrlKey: true });
    const dialog = await screen.findByRole("dialog");
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    fireEvent.keyDown(window, { key: "/", metaKey: true });
    await screen.findByRole("dialog");
  });

  it("does not open while typing ? in an input", async () => {
    render(
      <>
        <Harness />
        <ShortcutHelpDialog />
      </>,
    );
    const input = screen.getByRole("textbox", { name: "note" });
    input.focus();
    fireEvent.keyDown(input, { key: "?" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("the shared shortcut-help matcher", () => {
  it("ignores every typing surface", () => {
    for (const tag of ["input", "textarea", "select"]) {
      const node = document.createElement(tag);
      document.body.appendChild(node);
      expect(isEditableKeyboardTarget(node)).toBe(true);
      node.remove();
    }
    const editable = document.createElement("div");
    // jsdom does not implement isContentEditable; define it directly.
    Object.defineProperty(editable, "isContentEditable", { value: true });
    document.body.appendChild(editable);
    expect(isEditableKeyboardTarget(editable)).toBe(true);
    editable.remove();
    expect(isEditableKeyboardTarget(document.createElement("button"))).toBe(
      false,
    );
  });

  it("consumes ? and Ctrl-⌘-/ outside typing surfaces only", () => {
    const question = new KeyboardEvent("keydown", { key: "?", cancelable: true });
    expect(handleShortcutHelpKey(question)).toBe(true);
    expect(question.defaultPrevented).toBe(true);

    const plainSlash = new KeyboardEvent("keydown", {
      key: "/",
      cancelable: true,
    });
    expect(handleShortcutHelpKey(plainSlash)).toBe(false);

    const input = document.createElement("input");
    document.body.appendChild(input);
    const typed = new KeyboardEvent("keydown", { key: "?", cancelable: true });
    Object.defineProperty(typed, "target", { value: input });
    expect(handleShortcutHelpKey(typed)).toBe(false);
    expect(typed.defaultPrevented).toBe(false);
    input.remove();
  });
});
