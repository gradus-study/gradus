// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * A CodeMirror selection in document offsets.
 *
 * Both editors (the composer and the side panel) hold the same Markdown
 * document, so moving the user between them means carrying this pair across
 * unchanged — no conversion, no Markdown round-trip.
 */
export interface EditorSelection {
  anchor: number;
  head: number;
}

export function clampPosition(position: number, length: number): number {
  if (!Number.isFinite(position)) return length;
  return Math.max(0, Math.min(Math.trunc(position), length));
}

export function clampEditorSelection(
  selection: EditorSelection | null | undefined,
  length: number,
): EditorSelection {
  if (!selection) return { anchor: length, head: length };
  return {
    anchor: clampPosition(selection.anchor, length),
    head: clampPosition(selection.head, length),
  };
}

/** A collapsed caret at the end of a document. */
export function selectionAtEnd(text: string): EditorSelection {
  return { anchor: text.length, head: text.length };
}

