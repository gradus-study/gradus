// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The uploads of this page.
 *
 * They are kept outside React so that an upload goes on when its composer is taken down, as when
 * the student opens another conversation; the draft of the first one then finds it again by key.
 */
import { useSyncExternalStore } from "react";

import type { SchemaUploadedFile } from "@/contracts/generated/api";
import {
  deleteUpload,
  uploadContentUrl,
  UploadError,
  uploadFile,
  type UploadFailure,
} from "@/features/chat/api/file-uploads";
import { filesTakenBy, type MessageAttachment } from "@/features/chat/model/attachments";
import { apiUrl } from "@/lib/api";
import { randomUuid } from "@/lib/random-uuid";
import {
  onPageAccountLeft,
  onRecoveryPrincipalChange,
  pageAccount,
  recoveryPrincipal,
} from "@/lib/recovery-principal";

export type UploadState =
  | { state: "uploading"; percent: number }
  | { state: "stored"; file: SchemaUploadedFile }
  | { state: "failed"; failure: UploadFailure | "expired"; message: string; retryable: boolean };

interface Upload {
  /** Let go once a message has it. */
  file?: File;
  status: UploadState;
  abort: AbortController;
}

/** More at once would only slow each other down on a phone's connection. */
const AT_ONCE = 3;

const uploads = new Map<string, Upload>();
const waiting: string[] = [];
let running = 0;
let version = 0;
const listeners = new Set<() => void>();
/** Local copies by upload id: a sent picture must not blink while its new address loads. */
const localCopies = new Map<string, string>();
const objectUrls = new Map<string, string>();
/** Addresses that stopped working when a message took their file, and the file's place since. */
const moved = new Map<string, string>();

function changed(): void {
  version += 1;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Render again whenever an upload of this page moves on. */
export function useUploads(): void {
  useSyncExternalStore(
    subscribe,
    () => version,
    () => 0,
  );
}

function setStatus(key: string, status: UploadState): void {
  const upload = uploads.get(key);
  if (!upload) return;
  upload.status = status;
  changed();
}

function enqueue(key: string): void {
  waiting.push(key);
  startNext();
}

function startNext(): void {
  // While the account is asked again it may be another one's session that would take the file.
  if (pageAccount() && !recoveryPrincipal()) return;
  while (running < AT_ONCE) {
    const key = waiting.shift();
    if (!key) return;
    if (uploads.has(key)) void run(key);
  }
}

async function run(key: string): Promise<void> {
  const upload = uploads.get(key)!;
  const { file, abort } = upload;
  if (!file) return;
  running += 1;
  try {
    const stored = await uploadFile(file, {
      signal: abort.signal,
      onProgress: (sent) => {
        const percent = Math.min(99, Math.floor((sent / file.size) * 100));
        if (upload.status.state === "uploading" && upload.status.percent !== percent) {
          setStatus(key, { state: "uploading", percent });
        }
      },
    });
    if (uploads.has(key)) {
      localCopies.set(stored.upload_id, localUrl(key)!);
      setStatus(key, { state: "stored", file: stored });
    } else {
      deleteUpload(stored.upload_id); // Removed while the answer was on its way.
    }
  } catch (error) {
    if (abort.signal.aborted) return;
    const { failure, message } =
      error instanceof UploadError ? error : new UploadError("interrupted");
    setStatus(key, { state: "failed", failure, message, retryable: failure !== "too_large" });
  } finally {
    running -= 1;
    startNext();
  }
}

/** What has not arrived for the account that left must not go on in the name of the next one. */
function stopUnfinished(): void {
  waiting.length = 0;
  for (const [key, { status, abort }] of uploads) {
    if (status.state !== "uploading") continue;
    abort.abort();
    setStatus(key, { state: "failed", failure: "signed_out", message: "", retryable: true });
  }
}

if (typeof window !== "undefined") {
  onPageAccountLeft(stopUnfinished);
  onRecoveryPrincipalChange(startNext);
}

/** Upload a file; the answer is the key by which this page knows it. */
export function startUpload(file: File): string {
  const key = randomUuid();
  uploads.set(key, {
    file,
    status: { state: "uploading", percent: 0 },
    abort: new AbortController(),
  });
  enqueue(key);
  return key;
}

export function uploadState(key: string): UploadState | undefined {
  return uploads.get(key)?.status;
}

/** Send the file once more, from its beginning. */
export function retryUpload(key: string): void {
  const upload = uploads.get(key);
  if (!upload?.file || upload.status.state === "uploading") return;
  upload.abort = new AbortController();
  setStatus(key, { state: "uploading", percent: 0 });
  enqueue(key);
}

/** Stop an upload or drop its file, here and on the server. */
export function removeUpload(key: string): void {
  const upload = uploads.get(key);
  if (!upload) return;
  uploads.delete(key);
  upload.abort.abort();
  if (upload.status.state === "stored") {
    const id = upload.status.file.upload_id;
    localCopies.delete(id);
    deleteUpload(id);
  }
  const url = objectUrls.get(key);
  if (url) URL.revokeObjectURL(url);
  objectUrls.delete(key);
  changed();
}

/** Let go of this page's copy of a file that the server serves at `url`. */
function release(id: string, url: string): void {
  if (moved.has(uploadContentUrl(id))) return;
  moved.set(uploadContentUrl(id), url);
  changed();
  const [key, upload] =
    [...uploads].find(
      ([, { status }]) => status.state === "stored" && status.file.upload_id === id,
    ) ?? [];
  if (!key || !upload || upload.status.state !== "stored") return;
  const drop = () => {
    upload.file = undefined;
    localCopies.delete(id);
    const local = objectUrls.get(key);
    objectUrls.delete(key);
    if (local) moved.set(local, url);
    changed();
    if (local) URL.revokeObjectURL(local);
  };
  if (!upload.status.file.mime_type.startsWith("image/")) {
    drop();
    return;
  }
  // The picture stays on screen until the browser has the server's; if that fails, for good.
  const picture = new Image();
  picture.onload = drop;
  picture.src = apiUrl(url);
}

/** The server has admitted a message: its files are the conversation's now. */
export function releaseSentFiles(sessionId: string, attachments: MessageAttachment[]): void {
  for (const { id, url, upload } of filesTakenBy(sessionId, attachments)) {
    if (id && url && upload) release(id, url);
  }
}

/** Where the file at `url` is now. */
export function currentUrl(url: string | undefined): string | undefined {
  return url && (moved.get(url) ?? url);
}

/** `currentUrl`, followed while the component is shown. */
export function useCurrentUrl(url: string | undefined): string | undefined {
  return useSyncExternalStore(
    subscribe,
    () => currentUrl(url),
    () => url,
  );
}

/** Render again when files of this page move into a conversation. */
export function useMovedFiles(): void {
  useSyncExternalStore(
    subscribe,
    () => moved.size,
    () => 0,
  );
}

/** The file as this page has it, before the server does. */
export function localUrl(key: string): string | undefined {
  const file = uploads.get(key)?.file;
  if (!file) return undefined;
  const url = objectUrls.get(key) ?? URL.createObjectURL(file);
  objectUrls.set(key, url);
  return url;
}

/**
 * Where the bytes of a message's file are: the page's own copy, its place in the conversation, or
 * the unsent uploads.
 */
export function attachmentSourceUrl(
  { id, url, upload }: { id?: string; url?: string; upload?: boolean },
  { preferLocal = false } = {},
): string | undefined {
  const local = id ? localCopies.get(id) : undefined;
  if (preferLocal && local) return local;
  return url || local || (upload && id ? currentUrl(uploadContentUrl(id)) : undefined);
}
