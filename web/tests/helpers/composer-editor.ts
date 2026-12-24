// MIT-licensed project file (not derived from DeepTutor sources).

import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { EditorView } from "@codemirror/view";
import { expect } from "vitest";

/**
 * Read and replace the composer document in either mounting state.
 *
 * `ComposerInput` starts on a plain textarea and swaps in CodeMirror once its
 * chunk resolves. Tests that only need "the user typed this" should not care
 * which one is mounted; assertions about editor behaviour wait for the view
 * explicitly.
 */
export function editorViewFor(element: HTMLElement): EditorView | null {
  return EditorView.findFromDOM(element);
}

/**
 * Wait for the lazily imported editor to replace the composer's placeholder.
 *
 * The query has to run on every tick: the element that exists before the chunk
 * resolves is the fallback textarea, and it is unmounted when CodeMirror takes
 * over. Capturing it once would wait forever. The longer timeout covers a
 * parallel suite where several workers compile the editor chunk at once.
 */
export async function waitForComposerEditor(): Promise<HTMLElement> {
  let element: HTMLElement | null = null;
  await waitFor(
    () => {
      element =
        screen
          .queryAllByRole("textbox")
          .find((candidate) => editorViewFor(candidate) !== null) ?? null;
      expect(element).not.toBeNull();
    },
    { timeout: 5000 },
  );
  if (!element) throw new Error("The CodeMirror editor did not mount");
  return element;
}

/** Wait for CodeMirror to mount inside an already-stable container. */
export async function waitForEditor(element: HTMLElement): Promise<void> {
  await waitFor(() => expect(editorViewFor(element)).not.toBeNull(), {
    timeout: 5000,
  });
}

export function replaceComposerText(element: HTMLElement, value: string): void {
  const view = EditorView.findFromDOM(element);
  if (!view) {
    if (element instanceof HTMLTextAreaElement) {
      fireEvent.change(element, { target: { value } });
      return;
    }
    throw new Error("The composer is neither a CodeMirror editor nor a textarea");
  }
  act(() => {
    view.dispatch({
      changes: { from: 0, to: view.state.doc.length, insert: value },
      selection: { anchor: value.length, head: value.length },
    });
  });
}

export function composerText(element: HTMLElement): string {
  const view = EditorView.findFromDOM(element);
  if (view) return view.state.doc.toString();
  return element instanceof HTMLTextAreaElement ? element.value : "";
}

export function composerSelection(element: HTMLElement): { anchor: number; head: number } | null {
  const view = EditorView.findFromDOM(element);
  if (!view) return null;
  const main = view.state.selection.main;
  return { anchor: main.anchor, head: main.head };
}

