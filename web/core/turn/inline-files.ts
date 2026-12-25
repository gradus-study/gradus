// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Files that older pages kept as base64: in drafts, in messages that were never sent, and in
 * messages saved before files had their own storage. They are only read, never written.
 */
export interface InlineFile {
  filename?: string;
  base64?: string;
  mimeType?: string;
}

/** Null when nothing is stored or it is damaged. */
export function inlineFile({ filename, base64, mimeType }: InlineFile): File | null {
  if (!base64) return null;
  try {
    const encoded = base64.slice(base64.indexOf(",") + 1);
    const bytes = Uint8Array.from(atob(encoded), (char) => char.charCodeAt(0));
    return new File([bytes], filename || "file", {
      type: mimeType || "application/octet-stream",
    });
  } catch {
    return null;
  }
}

export function inlineText(base64: string): string {
  try {
    return new TextDecoder().decode(
      Uint8Array.from(atob(base64), (char) => char.charCodeAt(0)),
    );
  } catch {
    return "";
  }
}
