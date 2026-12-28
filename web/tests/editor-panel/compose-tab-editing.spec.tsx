// MIT-licensed project file (not derived from DeepTutor sources).
// Compose tab editing, sending, and draft restoration.
import {
  act,
  cleanup,
  fireEvent,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import { composeEditor, composeTabButton, expand, renderHarness } from "@/tests/helpers/composer-panel";
import {
  composerSelection,
  composerText,
  editorViewFor,
  replaceComposerText,
  waitForComposerEditor,
  waitForEditor,
} from "../helpers/composer-editor";
import { installViewport } from "../helpers/viewport";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const device = vi.hoisted(() => ({ mobile: false }));

// The screen width, read through the real useDevice.
installViewport(() => device.mobile);

beforeEach(() => {
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  device.mobile = false;
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    value: 1024,
  });
  device.mobile = false;
  delete (window as { visualViewport?: VisualViewport }).visualViewport;
  window.localStorage.clear();
});

it("opens Compose once when expanded before the editor has loaded", async () => {
  const openComposeTabRequest = vi.fn();
  renderHarness({ onOpenComposeTabRequest: openComposeTabRequest });

  fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));

  expect(openComposeTabRequest).toHaveBeenCalledTimes(1);
  await composeTabButton();
  await composeEditor();
  expect(openComposeTabRequest).toHaveBeenCalledTimes(1);
});

it("expand opens the sidebar on a Compose tab with the draft and caret", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "first line\nsecond line");
  act(() => {
    const view = editorViewFor(composer)!;
    view.dispatch({ selection: { anchor: 6, head: 10 } });
  });

  await expand();

  const tab = await composeTabButton();
  expect(tab).toHaveAttribute("aria-pressed", "true");
  const editor = await composeEditor();
  expect(composerText(editor)).toBe("first line\nsecond line");
  expect(composerSelection(editor)).toEqual({ anchor: 6, head: 10 });

  // The composer keeps a read-only summary while the tab owns the document.
  expect(
    screen.getByRole("button", {
      name: /first line.*Editing in the side panel/,
    }),
  ).toBeInTheDocument();
});

it("queues the Expand editor click through the blur composition commit", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();
  fireEvent.compositionStart(composer);
  fireEvent.blur(composer);
  fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));

  expect(screen.queryByRole("dialog", { name: "Viewer panel" })).toBeNull();
  await screen.findByRole("dialog", { name: "Viewer panel" });
  expect(await composeTabButton()).toHaveAttribute("aria-pressed", "true");
});

it("sends from the Compose tab, closes it and focuses the inline composer", async () => {
  const onSend = vi.fn();
  renderHarness({ onSend });
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "send from the tab");

  await expand();
  await composeEditor();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(onSend).toHaveBeenCalledExactlyOnceWith("send from the tab");
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
  );

  const restored = screen.getByRole("textbox");
  await waitForEditor(restored);
  expect(composerText(restored)).toBe("");
  await waitFor(() => expect(restored).toHaveFocus());
});

it("queues Compose-tab Send through the blur composition commit", async () => {
  const onSend = vi.fn();
  renderHarness({ onSend });
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "queued panel send");
  await expand();
  const editor = await composeEditor();

  fireEvent.compositionStart(editor);
  fireEvent.blur(editor);
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(onSend).not.toHaveBeenCalled();
  await waitFor(() =>
    expect(onSend).toHaveBeenCalledExactlyOnceWith("queued panel send"),
  );
});

it("deduplicates panel Send double clicks during composition with attachments", async () => {
  const onSend = vi.fn();
  renderHarness({ onSend, attachments: 1 });
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "汉字");
  await expand();
  const editor = await composeEditor();
  fireEvent.compositionStart(editor);
  const send = screen.getByRole("button", { name: "Send" });
  fireEvent.click(send);
  fireEvent.click(send);
  expect(onSend).not.toHaveBeenCalled();

  fireEvent.compositionEnd(editor);
  fireEvent.input(editor, {
    inputType: "insertFromComposition",
    data: "汉字",
    isComposing: false,
  });
  vi.useFakeTimers();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30);
  });
  vi.useRealTimers();
  expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
});

it("closing the Compose tab with × returns the draft and caret", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "draft");

  await expand();
  const editor = await composeEditor();
  replaceComposerText(editor, "edited in the tab");
  act(() => {
    const view = editorViewFor(editor)!;
    view.dispatch({ selection: { anchor: 2, head: 7 } });
  });

  fireEvent.click(screen.getByRole("button", { name: "Close tab" }));
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
  );

  const restored = screen.getByRole("textbox");
  await waitForEditor(restored);
  expect(composerText(restored)).toBe("edited in the tab");
  expect(composerSelection(restored)).toEqual({ anchor: 2, head: 7 });
});

it("keeps at most one Compose tab per conversation", async () => {
  const { viewerRef } = renderHarness();
  await waitForComposerEditor();

  await expand();
  await composeTabButton();

  act(() => {
    viewerRef.current?.openComposeTab();
    viewerRef.current?.openComposeTab();
  });
  expect(screen.getAllByRole("button", { name: "Compose" })).toHaveLength(1);

  // The summary is the composer's other route back to the same tab.
  fireEvent.click(screen.getByRole("button", { name: /Editing in the side panel/ }));
  expect(screen.getAllByRole("button", { name: "Compose" })).toHaveLength(1);
});

it("opens and closes the Compose tab with Ctrl+Shift+E", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();

  fireEvent.keyDown(composer, {
    key: "E",
    code: "KeyE",
    ctrlKey: true,
    shiftKey: true,
  });
  await composeTabButton();
  const editor = await composeEditor();

  fireEvent.keyDown(editor, {
    key: "E",
    code: "KeyE",
    ctrlKey: true,
    shiftKey: true,
  });
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
  );
});
