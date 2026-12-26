// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/attachment-limits.ts.

import { apiFetch, apiUrl } from "../http/client";
import { extOf, SUPPORTED_DOC_EXTS } from "./file-kinds";

const MB = 1024 * 1024;

/**
 * Until the server has answered: one file of a format the library does not take, as in the
 * defaults of `deeptutor/services/config/runtime_settings.py`.
 */
export const DEFAULT_MAX_ATTACHMENT_BYTES = 80 * MB;
/** Until the server has answered: one document of the library. */
export const DEFAULT_LIBRARY_FILE_BYTES = 200 * MB;

/** The new files of one message together, whatever their formats. */
export const MESSAGE_LIMITS = { bytes: 200 * MB, photos: 9 } as const;

/**
 * The runtime limits for one file, as the server gives them.
 *
 * The cap for files outside the library's formats lives in `data/user/settings/system.json` (editable at
 * /settings#attachments) and is enforced server-side on every upload; the
 * composer mirrors it client-side so oversized picks are rejected before a
 * pointless upload. The default applies until the fetch resolves.
 */
export interface AttachmentLimits {
  maxFileBytes: number;
  /** Documents of the library's formats: a large one is kept there. */
  library?: { maxFileBytes: number; extensions: ReadonlySet<string>; anyFormat: boolean };
}

/** Until the server has answered. */
const DEFAULT_LIBRARY = {
  maxFileBytes: DEFAULT_LIBRARY_FILE_BYTES,
  extensions: new Set<string>(SUPPORTED_DOC_EXTS),
  anyFormat: false,
};

export const DEFAULT_ATTACHMENT_LIMITS: AttachmentLimits = {
  maxFileBytes: DEFAULT_MAX_ATTACHMENT_BYTES,
  library: DEFAULT_LIBRARY,
};

/** Pictures go to the tutor whole; the library's limit is not theirs, although it takes them. */
const IMAGE_EXTS = new Set([
  ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif",
]);

/** As `size_limit` in the server's unsent_uploads.py decides it. */
export function fileSizeLimit(filename: string, limits: AttachmentLimits): number {
  const { maxFileBytes, library = DEFAULT_LIBRARY } = limits;
  const ext = extOf(filename);
  return !IMAGE_EXTS.has(ext) && (library.anyFormat || library.extensions.has(ext))
    ? library.maxFileBytes
    : maxFileBytes;
}

const positive = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;

async function readPolicy(path: string): Promise<Record<string, unknown> | null> {
  try {
    const response = await apiFetch(apiUrl(path));
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

async function fetchAttachmentLimits(): Promise<AttachmentLimits> {
  const [chat, library] = await Promise.all([
    readPolicy("/api/settings/chat-attachments"),
    readPolicy("/api/knowledge-bases/supported-file-types"),
  ]);
  const fileBytes = positive(
    (chat?.effective as { max_file_bytes?: unknown } | undefined)?.max_file_bytes,
  );
  const libraryBytes = positive(library?.max_file_size_bytes);
  const limits = {
    maxFileBytes: fileBytes ?? DEFAULT_MAX_ATTACHMENT_BYTES,
    library: libraryBytes
      ? {
          maxFileBytes: libraryBytes,
          extensions: new Set(library?.extensions as string[]),
          anyFormat: library?.allow_any_extension === true,
        }
      : DEFAULT_LIBRARY,
  };
  if (fileBytes && libraryBytes) cached = limits;
  return limits;
}

// Several composers (home chat, book panel, quiz follow-up) mount
// at once; share one fetch and keep the resolved value for the session.
// Admin edits land on the next full page load, which is fine for a policy
// that changes rarely.
let cached: AttachmentLimits | null = null;
let inflight: Promise<AttachmentLimits> | null = null;

/** The limits the server gave, or null until it has answered in full. */
export function knownAttachmentLimits(): AttachmentLimits | null {
  return cached;
}

export function loadAttachmentLimits(): Promise<AttachmentLimits> {
  if (cached) return Promise.resolve(cached);
  if (!inflight) {
    inflight = fetchAttachmentLimits().finally(() => {
      inflight = null;
    });
  }
  return inflight;
}
