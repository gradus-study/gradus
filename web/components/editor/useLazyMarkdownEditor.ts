// MIT-licensed project file (not derived from DeepTutor sources).

"use client";

import { useEffect, useState, type ComponentType } from "react";

import type { MarkdownEditorProps } from "./MarkdownEditorImpl";

export type LazyMarkdownEditorStatus = "loading" | "ready" | "error";

export interface LazyMarkdownEditorState {
  Editor: ComponentType<MarkdownEditorProps> | null;
  status: LazyMarkdownEditorStatus;
}

let cachedEditor: ComponentType<MarkdownEditorProps> | null = null;
let pendingImport: Promise<ComponentType<MarkdownEditorProps>> | null = null;

/**
 * Load and cache the CodeMirror editor module so subsequent mounts render it
 * synchronously without flashing the fallback textarea.
 */
function loadMarkdownEditor(): Promise<ComponentType<MarkdownEditorProps>> {
  if (cachedEditor) return Promise.resolve(cachedEditor);
  if (!pendingImport) {
    pendingImport = import("./MarkdownEditorImpl").then(
      (module) => {
        cachedEditor = module.default;
        return module.default;
      },
      (error: unknown) => {
        pendingImport = null;
        throw error;
      },
    );
  }
  return pendingImport;
}

/**
 * Load the CodeMirror editor in the browser, after paint.
 *
 * The module reads `window` at import time (it hands KaTeX to
 * `codemirror-live-markdown`), so it must never be part of the server bundle.
 * A plain dynamic `import()` inside an effect is exactly that: nothing
 * executes until the component is mounted in a browser. Keeping the result in
 * state also gives the composer a real failure state — `next/dynamic` has a
 * loading slot but no rejected-import hook, and the fallback textarea has to
 * stay functional when the chunk cannot be fetched.
 */
export function useLazyMarkdownEditor(): LazyMarkdownEditorState {
  const [state, setState] = useState<LazyMarkdownEditorState>(() =>
    cachedEditor
      ? { Editor: cachedEditor, status: "ready" }
      : { Editor: null, status: "loading" },
  );

  useEffect(() => {
    if (cachedEditor) return;
    let cancelled = false;
    void loadMarkdownEditor()
      .then((Editor) => {
        if (cancelled) return;
        setState({ Editor, status: "ready" });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        console.warn("[MarkdownEditor] failed to load; using the plain textarea", error);
        setState({ Editor: null, status: "error" });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return state;
}
