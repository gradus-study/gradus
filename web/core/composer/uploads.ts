// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The uploads of this page.
 *
 * They belong to no composer, so that an upload goes on when the student opens another
 * conversation; the draft of the first one then finds it again by key.
 */
import type { SchemaUploadedFile } from "@/contracts/generated/api";
import {
  deleteUpload,
  uploadContentUrl,
  UploadError,
  uploadFile,
  type UploadFailure,
} from "../turn/file-uploads";
import { filesTakenBy, type MessageAttachment } from "../turn/attachments";
import { apiUrl } from "../http/client";
import { randomUuid } from "../random-uuid";
import {
  onPageAccountLeft,
  onRecoveryPrincipalChange,
  pageAccount,
  recoveryPrincipal,
} from "../account/recovery-principal";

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
const storedListeners = new Set<(key: string, file: StoredFile, account: string | null) => void>();
/** Local copies by upload id: a sent picture must not blink while its new address loads. */
const localCopies = new Map<string, string>();
const objectUrls = new Map<string, string>();
/** Addresses that stopped working when a message took their file, and the file's place since. */
const moved = new Map<string, string>();

function changed(): void {
  version += 1;
  listeners.forEach((listener) => listener());
}

export function subscribeToUploads(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Told of each upload that arrives, with the account it was sent for. */
export function onUploadStored(
  listener: (key: string, file: StoredFile, account: string | null) => void,
): () => void {
  storedListeners.add(listener);
  return () => storedListeners.delete(listener);
}

/** Another number after every change to an upload of this page. */
export function uploadsVersion(): number {
  return version;
}

/** How many addresses stopped working because a message took their file. */
export function movedFileCount(): number {
  return moved.size;
}

type StoredFile = ReturnType<typeof asStored>;

/** How the server names a file it has, and whether it is a picture by its content. */
export function asStored({
  upload_id: id, expires_at: expiresAt, filename, mime_type: mimeType,
}: SchemaUploadedFile) {
  const picture = mimeType.startsWith("image/") && mimeType !== "image/svg+xml";
  return { type: picture ? "image" : "file", filename, mimeType, stored: { id, expiresAt } };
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
  const account = pageAccount();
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
      storedListeners.forEach((listener) => listener(key, asStored(stored), account));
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
