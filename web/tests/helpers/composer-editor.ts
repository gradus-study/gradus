// MIT-licensed project file (not derived from DeepTutor sources).

import { act, screen, waitFor } from "@testing-library/react";
import { EditorView } from "@codemirror/view";
import { expect } from "vitest";

/**
 * Read and replace the CodeMirror document in the composer.
 */
export function editorViewFor(element: HTMLElement): EditorView | null {
  return EditorView.findFromDOM(element);
}

/**
 * Find the focusable CodeMirror input mounted by the composer.
 */
export async function waitForComposerEditor(): Promise<HTMLElement> {
  let element: HTMLElement | null = null;
  await waitFor(
    () => {
      element = screen.queryAllByRole("textbox").find((candidate) => editorViewFor(candidate) !== null) ?? null;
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
  if (!view) throw new Error("The composer CodeMirror editor is not mounted");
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

