// MIT-licensed project file (not derived from DeepTutor sources).
// Direct upload behavior tests with network and XMLHttpRequest replaced at the boundary.
import assert from "node:assert/strict";
import test from "node:test";

import { isPhotoFile, photoUploadSize, preparePhoto, UnreadablePhotoError } from "../../core/composer/photos";
import {
  deleteUpload, uploadContentUrl, uploadExists, uploadFile, uploadInlineFiles, UploadError,
} from "../../core/turn/file-uploads";
import {
  attachmentSourceUrl, asStored, currentUrl, localUrl, removeUpload, releaseSentFiles,
  retryUpload, startUpload, subscribeToUploads, uploadState, uploadsVersion,
} from "../../core/composer/uploads";

class FakeRequest {
  static requests: FakeRequest[] = [];
  upload: { onprogress?: (event: { loaded: number }) => void } = {};
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  onloadend?: () => void;
  status = 0;
  response: unknown;
  sent?: File;
  method = "";
  url = "";
  withCredentials = false;
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
    FakeRequest.requests.push(this);
  }
  setRequestHeader() {}
  send(file: File) { this.sent = file; }
  abort() { this.onabort?.(); this.onloadend?.(); }
  answer(status: number, response: unknown) {
    this.status = status;
    this.response = response;
    this.onload?.();
    this.onloadend?.();
  }
}

const stored = { upload_id: "u/1", filename: "lesson.pdf", mime_type: "application/pdf",
  size_bytes: 4, expires_at: 2000 };
const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

test("photo type checks reject SVG and accept raster MIME types or phone extensions", () => {
  assert.equal(isPhotoFile(new File(["x"], "page.jpg", { type: "image/jpeg" })), true);
  assert.equal(isPhotoFile(new File(["x"], "phone.HEIC")), true);
  assert.equal(isPhotoFile(new File(["x"], "drawing.svg", { type: "image/png" })), false);
  assert.equal(isPhotoFile(new File(["x"], "vector.bin", { type: "image/svg+xml" })), false);
  assert.equal(isPhotoFile(new File(["x"], "note.txt")), false);
});

test("photo sizing preserves ordinary pages, bounds giant images, and handles invalid dimensions", () => {
  assert.equal(photoUploadSize(5000, 4000, true), null);
  assert.deepEqual(photoUploadSize(12000, 8000, true), { width: 3200, height: 2133 });
  assert.deepEqual(photoUploadSize(4000, 10000, false), { width: 1600, height: 4000 });
  assert.deepEqual(photoUploadSize(0, 0, false), { width: 1, height: 1 });
});

test("photo preparation passes ordinary documents and reports undecodable HEIC clearly", async () => {
  const text = new File(["text"], "lesson.txt", { type: "text/plain" });
  assert.equal(await preparePhoto(text), text);
  const heic = new File(["unknown image bytes"], "scan.heic", { type: "image/heic" });
  await assert.rejects(preparePhoto(heic), UnreadablePhotoError);
  const svg = new File(["<svg/>"], "chart.svg", { type: "image/svg+xml" });
  assert.equal(await preparePhoto(svg), svg);
  const pngBytes = Uint8Array.from([137, 80, 78, 71, 13, 10, 26, 10, 0]);
  const renamed = await preparePhoto(new File([pngBytes], "camera-export.heic", { type: "image/heic" }));
  assert.deepEqual([renamed.name, renamed.type], ["camera-export.png", "image/png"]);
  const jpegBytes = Uint8Array.from([255, 216, 255, 0]);
  const renamedJpeg = await preparePhoto(
    new File([jpegBytes], "phone-photo.heic", { type: "image/heic" }),
  );
  assert.deepEqual([renamedJpeg.name, renamedJpeg.type], ["phone-photo.jpg", "image/jpeg"]);
});

test("upload requests report progress, map refusals, and reject connection failures", async (context) => {
  const originalRequest = globalThis.XMLHttpRequest;
  FakeRequest.requests = [];
  globalThis.XMLHttpRequest = FakeRequest as unknown as typeof XMLHttpRequest;
  context.after(() => { globalThis.XMLHttpRequest = originalRequest; });

  const sent: number[] = [];
  const request = uploadFile(new File(["abcd"], "a & b.pdf", { type: "application/pdf" }), {
    onProgress: (count) => sent.push(count),
  });
  const [xhr] = FakeRequest.requests;
  assert.equal(xhr.sent?.name, "a & b.pdf");
  const address = new URL(xhr.url, "https://study.invalid");
  assert.deepEqual(
    [xhr.method, address.pathname, address.searchParams.get("filename"), xhr.withCredentials],
    ["POST", "/files/uploads", "a & b.pdf", true],
  );
  xhr.upload.onprogress?.({ loaded: 3 });
  xhr.answer(201, stored);
  assert.deepEqual(await request, stored);
  assert.deepEqual(sent, [3]);
  assert.equal(uploadContentUrl("a/b"), "/files/uploads/a%2Fb/content");

  const refused = uploadFile(new File(["x"], "x"));
  FakeRequest.requests[1].answer(413, {
    detail: { error_code: "upload_too_large", message: "File exceeds 80 MB" },
  });
  await assert.rejects(refused, (error: unknown) =>
    error instanceof UploadError && error.failure === "too_large" &&
    error.message === "File exceeds 80 MB");

  const interrupted = uploadFile(new File(["x"], "x"));
  FakeRequest.requests[2].onerror?.();
  FakeRequest.requests[2].onloadend?.();
  await assert.rejects(interrupted, (error: unknown) =>
    error instanceof UploadError && error.failure === "interrupted");

  const signedOut = uploadFile(new File(["x"], "x"));
  FakeRequest.requests[3].answer(401, null);
  await assert.rejects(signedOut, (error: unknown) =>
    error instanceof UploadError && error.failure === "signed_out");

  const controller = new AbortController();
  const cancelled = uploadFile(new File(["x"], "x"), { signal: controller.signal });
  controller.abort();
  await assert.rejects(cancelled, (error: unknown) =>
    error instanceof DOMException && error.name === "AbortError");
});

test("inline attachments upload once and damaged bytes fail with an actionable type", async (context) => {
  const originalRequest = globalThis.XMLHttpRequest;
  FakeRequest.requests = [];
  globalThis.XMLHttpRequest = FakeRequest as unknown as typeof XMLHttpRequest;
  context.after(() => { globalThis.XMLHttpRequest = originalRequest; });

  const uploaded = uploadInlineFiles([
    { type: "file", filename: "note.txt", mime_type: "text/plain", base64: "aGVsbG8=" },
    { type: "file", filename: "already.pdf", mime_type: "application/pdf", id: "existing" },
  ]);
  assert.equal(FakeRequest.requests.length, 1);
  FakeRequest.requests[0].answer(201, stored);
  assert.deepEqual(await uploaded, [
    { type: "file", filename: "note.txt", mime_type: "text/plain", id: "u/1", upload: true },
    { type: "file", filename: "already.pdf", mime_type: "application/pdf", id: "existing" },
  ]);
  await assert.rejects(
    uploadInlineFiles([{ type: "file", filename: "lost.txt", base64: "%%%" }]),
    (error: unknown) => error instanceof UploadError && error.failure === "interrupted",
  );
});

test("upload existence treats only a confirmed 404 as missing and delete tolerates network loss", async (context) => {
  const originalFetch = globalThis.fetch;
  const results: Array<Response | Error> = [
    new Response(null, { status: 404 }),
    new Response(null, { status: 204 }),
    new Error("offline"),
  ];
  globalThis.fetch = (async () => {
    const result = results.shift()!;
    if (result instanceof Error) throw result;
    return result;
  }) as typeof fetch;
  context.after(() => { globalThis.fetch = originalFetch; });
  assert.equal(await uploadExists("missing"), false);
  assert.equal(await uploadExists("present"), true);
  assert.equal(await uploadExists("unknown"), true);
  deleteUpload("expired");
  await settle();
});

test("page uploads keep a local file through failure, retry, and server acceptance", async (context) => {
  const originalRequest = globalThis.XMLHttpRequest;
  const originalFetch = globalThis.fetch;
  FakeRequest.requests = [];
  globalThis.XMLHttpRequest = FakeRequest as unknown as typeof XMLHttpRequest;
  globalThis.fetch = (async () => new Response(null, { status: 204 })) as typeof fetch;
  context.after(() => {
    globalThis.XMLHttpRequest = originalRequest;
    globalThis.fetch = originalFetch;
  });

  const key = startUpload(new File(["worksheet"], "worksheet.png", { type: "image/png" }), "upload-key");
  const firstRequest = FakeRequest.requests[0];
  assert.deepEqual(uploadState(key), { state: "uploading", percent: 0 });
  retryUpload(key);
  assert.equal(FakeRequest.requests.length, 1);
  firstRequest.answer(413, {
    detail: { error_code: "upload_too_large", message: "File is too large" },
  });
  await settle();
  assert.deepEqual(uploadState(key), {
    state: "failed", failure: "too_large", message: "File is too large", retryable: false,
  });
  removeUpload(key);
  // The failed oversized file is still removable, and a repeated remove is harmless.
  removeUpload(key);
  assert.equal(uploadState(key), undefined);

  const secondKey = startUpload(new File(["page"], "page.png", { type: "image/png" }), "upload-key-2");
  const local = localUrl(secondKey)!;
  assert.match(local, /^blob:/);
  FakeRequest.requests[1].answer(201, {
    ...stored, upload_id: "stored-page", filename: "page.png", mime_type: "image/png",
  });
  await settle();
  assert.deepEqual(asStored({
    ...stored, upload_id: "stored-page", filename: "page.png", mime_type: "image/png",
  }), {
    type: "image", filename: "page.png", mimeType: "image/png",
    stored: { id: "stored-page", expiresAt: 2000 },
  });
  assert.equal(localUrl(secondKey), local);
  assert.equal(attachmentSourceUrl({ id: "stored-page", upload: true }, { preferLocal: true }),
    local);
  removeUpload(secondKey);
  await settle();

  const cancelled = startUpload(new File(["cancel"], "cancel.pdf"), "upload-cancelled");
  const cancelledRequest = FakeRequest.requests[2];
  let aborted = false;
  cancelledRequest.onabort = ((stop) => () => { aborted = true; stop?.(); })(cancelledRequest.onabort);
  removeUpload(cancelled);
  assert.equal(aborted, true);
  await settle();
  assert.equal(uploadState(cancelled), undefined);
  assert.equal(FakeRequest.requests.length, 3);

  const changes: number[] = [];
  const stop = subscribeToUploads(() => changes.push(uploadsVersion()));
  const pdfKey = startUpload(new File(["saved"], "saved.pdf"), "upload-sent-pdf");
  const localPdf = localUrl(pdfKey)!;
  FakeRequest.requests[3].answer(201, { ...stored, upload_id: "sent-pdf" });
  await settle();
  releaseSentFiles("session/a", [
    { type: "file", id: "sent-pdf", filename: "saved.pdf", mime_type: "application/pdf", upload: true },
  ]);
  assert.equal(localUrl(pdfKey), undefined);
  assert.equal(currentUrl(localPdf), "/files/attachments/session%2Fa/sent-pdf/saved.pdf");
  assert.equal(
    attachmentSourceUrl({ id: "sent-pdf", upload: true }),
    "/files/attachments/session%2Fa/sent-pdf/saved.pdf",
  );
  assert.ok(changes.length >= 3);
  stop();
  removeUpload(pdfKey);
  await settle();
});
