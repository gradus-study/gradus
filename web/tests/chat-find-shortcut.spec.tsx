import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Search } from "lucide-react";
import { useEffect, useRef } from "react";
import { describe, expect, it } from "vitest";

import HeaderActionButton from "@/features/chat/components/HeaderActionButton";
import { useChatFindShortcut } from "@/hooks/useChatFindShortcut";
import { SHORTCUTS } from "@/lib/shortcuts";

function FindInput({ focusRequest }: { focusRequest: number }) {
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    inputRef.current?.focus();
  }, [focusRequest]);
  return <input ref={inputRef} aria-label="Find in this conversation" />;
}

function Harness({
  enabled = true,
  dialog = false,
  alertDialog = false,
  hiddenDialog = false,
}: {
  enabled?: boolean;
  dialog?: boolean;
  alertDialog?: boolean;
  hiddenDialog?: boolean;
}) {
  const { rootRef, findOpen, openFind, closeFind, focusRequest } =
    useChatFindShortcut(enabled);
  return (
    <div>
      <div ref={rootRef} tabIndex={-1} data-testid="chat-root">
        <textarea aria-label="Composer" />
        <button type="button">Inside action</button>
      </div>
      <button type="button" data-testid="outside">
        Outside action
      </button>
      <span data-testid="find-state">{findOpen ? "open" : "closed"}</span>
      {findOpen ? <FindInput focusRequest={focusRequest} /> : null}
      <button type="button" onClick={openFind}>
        Header search
      </button>
      {findOpen ? (
        <button type="button" onClick={closeFind}>
          Close search
        </button>
      ) : null}
      {dialog ? (
        <div role="dialog" aria-modal="true">
          Dialog
        </div>
      ) : null}
      {alertDialog ? <div role="alertdialog">Confirm</div> : null}
      {hiddenDialog ? (
        // The viewer panel is always mounted and marks itself hidden this
        // way while closed; it must not keep the shortcut hostage.
        <div role="dialog" aria-hidden="true" inert={true}>
          Closed viewer
        </div>
      ) : null}
    </div>
  );
}

function findState() {
  return screen.getByTestId("find-state").textContent;
}

function pressFind(extra: KeyboardEventInit = {}) {
  // Both modifiers make the matcher pass whichever platform jsdom reports.
  return fireEvent.keyDown(window, {
    key: "f",
    code: "KeyF",
    ctrlKey: true,
    metaKey: true,
    ...extra,
  });
}

describe("chat find shortcut", () => {
  it("opens while the chat is mounted without a prior click inside it", () => {
    render(<Harness />);
    // The page starts on body; the conversation is still the active surface.
    expect(document.activeElement).toBe(document.body);

    expect(pressFind()).toBe(false);
    expect(findState()).toBe("open");
    expect(
      screen.getByRole("textbox", { name: "Find in this conversation" }),
    ).toHaveFocus();
  });

  it("opens from the composer and Escape returns focus there", () => {
    render(<Harness />);
    const composer = screen.getByRole("textbox", { name: "Composer" });
    composer.focus();

    expect(pressFind()).toBe(false);
    expect(findState()).toBe("open");
    expect(
      screen.getByRole("textbox", { name: "Find in this conversation" }),
    ).toHaveFocus();

    expect(fireEvent.keyDown(window, { key: "Escape" })).toBe(false);
    expect(findState()).toBe("closed");
    expect(composer).toHaveFocus();
  });

  it("returns focus to the header button that opened it", () => {
    render(<Harness />);
    const header = screen.getByRole("button", { name: "Header search" });
    header.focus();
    fireEvent.click(header);
    expect(findState()).toBe("open");

    fireEvent.keyDown(window, { key: "Escape" });
    expect(findState()).toBe("closed");
    expect(header).toHaveFocus();
  });

  it("refocuses the input when the shortcut reopens an already open find", () => {
    render(<Harness />);
    pressFind();
    const input = screen.getByRole("textbox", {
      name: "Find in this conversation",
    });
    expect(input).toHaveFocus();

    input.blur();
    expect(input).not.toHaveFocus();

    expect(pressFind()).toBe(false);
    expect(findState()).toBe("open");
    expect(input).toHaveFocus();
  });

  it("refocuses the input when the header button is clicked while open", () => {
    render(<Harness />);
    pressFind();
    const input = screen.getByRole("textbox", {
      name: "Find in this conversation",
    });
    input.blur();
    expect(input).not.toHaveFocus();

    fireEvent.click(screen.getByRole("button", { name: "Header search" }));
    expect(findState()).toBe("open");
    expect(input).toHaveFocus();
  });

  it("falls back to the chat root when nothing had focus", () => {
    render(<Harness />);
    pressFind();
    fireEvent.keyDown(window, { key: "Escape" });

    expect(screen.getByTestId("chat-root")).toHaveFocus();
  });

  it("leaves native browser find alone before a conversation exists", () => {
    render(<Harness enabled={false} />);
    expect(pressFind()).toBe(true);
    expect(findState()).toBe("closed");
  });

  it("does not hijack plain F or the wrong modifiers", () => {
    render(<Harness />);
    expect(fireEvent.keyDown(window, { key: "f", code: "KeyF" })).toBe(true);
    expect(
      fireEvent.keyDown(window, {
        key: "f",
        code: "KeyF",
        ctrlKey: true,
        metaKey: true,
        altKey: true,
      }),
    ).toBe(true);
    expect(findState()).toBe("closed");
  });

  it("leaves Cmd/Ctrl+F to an open dialog and takes it back after", () => {
    const view = render(<Harness dialog />);

    // The dialog owns the keyboard: the browser's find or the dialog itself
    // should see the key, and no find bar should open behind a focus trap.
    expect(pressFind()).toBe(true);
    expect(findState()).toBe("closed");

    view.rerender(<Harness />);
    expect(pressFind()).toBe(false);
    expect(findState()).toBe("open");
  });

  it("ignores a dialog that is still mounted but hidden", () => {
    render(<Harness hiddenDialog />);

    expect(pressFind()).toBe(false);
    expect(findState()).toBe("open");
  });

  it("leaves Escape to an open dialog while the find bar is open", () => {
    const view = render(<Harness />);
    pressFind();
    expect(findState()).toBe("open");

    view.rerender(<Harness alertDialog />);

    // The dialog closes on Escape; the find bar behind it stays open.
    expect(fireEvent.keyDown(window, { key: "Escape" })).toBe(true);
    expect(findState()).toBe("open");

    view.rerender(<Harness />);
    expect(fireEvent.keyDown(window, { key: "Escape" })).toBe(false);
    expect(findState()).toBe("closed");
  });

  it("announces the shared shortcut on the find header button", async () => {
    render(
      <HeaderActionButton
        onClick={() => {}}
        icon={Search}
        label="Find in this conversation"
        shortcut={SHORTCUTS.find}
      />,
    );
    const button = screen.getByRole("button", {
      name: "Find in this conversation",
    });
    expect(button).toHaveAttribute(
      "aria-keyshortcuts",
      "Control+F Meta+F",
    );

    fireEvent.pointerEnter(button.parentElement!, {
      pointerType: "mouse",
      clientX: 10,
      clientY: 10,
    });
    await waitFor(() =>
      expect(
        document.body.querySelector('[role="tooltip"].fixed kbd'),
      ).not.toBeNull(),
    );
    const keys = document.body.querySelector('[role="tooltip"].fixed kbd');
    expect(keys?.textContent).toMatch(/Ctrl|⌘/);
    expect(keys?.textContent).toContain("F");
  });
});
