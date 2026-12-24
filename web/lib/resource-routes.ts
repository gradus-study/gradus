// Modified by the Gradus project, 2026.

function segment(value: string): string {
  return encodeURIComponent(value.trim());
}

/**
 * Decode a dynamic resource route parameter back to its stored identity.
 *
 * Next.js keeps dynamic values URL-encoded in the client router tree, so
 * `useParams()` can return e.g. `%E5%9B%BD...` for a Chinese resource name.
 */
export function decodeResourceSegment(value?: string | null): string | null {
  const candidate = value?.trim();
  if (!candidate) return null;
  try {
    return decodeURIComponent(candidate).trim() || null;
  } catch {
    // Leave malformed external URLs usable instead of crashing the page.
    return candidate;
  }
}

export function knowledgeBaseRoute(name?: string | null): string {
  return name?.trim()
    ? `/knowledge-bases/${segment(name)}`
    : "/knowledge-bases";
}

/**
 * The catalogue page with one library selected and, optionally, one book's
 * detail open. `kb` takes an id or a library name; the page resolves a name to
 * the qualified id, so a reader that only knows the name can still link here.
 * `book` is the catalogue's document key, the identity both pages share.
 */
export function knowledgeBookRoute(
  kbReference?: string | null,
  documentKey?: string | null,
): string {
  const params = new URLSearchParams();
  if (kbReference?.trim()) params.set("kb", kbReference.trim());
  if (documentKey?.trim()) params.set("book", documentKey.trim());
  const query = params.toString();
  return query ? `/knowledge-bases?${query}` : "/knowledge-bases";
}
