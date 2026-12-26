// MIT-licensed project file (not derived from DeepTutor sources).
// HTTP and retry behavior at the public request boundary.
import assert from "node:assert/strict";
import test from "node:test";

import { ApiError } from "../../core/http/errors";
import { requestBlob, requestJson, requestVoid } from "../../core/http/client";
import { asksToComeBack, fetchList, spread, wait } from "../../core/http/try-again";

test("JSON requests retain structured server errors and return successful response data", async (context) => {
  const originalFetch = globalThis.fetch;
  const replies = [
    new Response('{"value":7}', { status: 200 }),
    new Response('{"error_code":"book_busy","message":"Try shortly","retryable":false}', {
      status: 503, headers: { "x-correlation-id": "req-7" },
    }),
    new Response("not json", { status: 200 }),
    new Response(null, { status: 500 }),
  ];
  const sent: Array<RequestInit | undefined> = [];
  globalThis.fetch = (async (_url: string, init?: RequestInit) => {
    sent.push(init);
    return replies.shift()!;
  }) as typeof fetch;
  context.after(() => { globalThis.fetch = originalFetch; });
  assert.deepEqual(await requestJson<{ value: number }>("/books"), { value: 7 });
  assert.equal(sent[0]?.credentials, "include");
  await assert.rejects(requestJson("/books", { scope: "session" }), (error: unknown) =>
    error instanceof ApiError && error.code === "book_busy" &&
    error.message === "Try shortly" && !error.retryable &&
    error.correlationId === "req-7" && error.appError.scope === "session");
  await assert.rejects(requestJson("/books"), (error: unknown) =>
    error instanceof ApiError && error.code === "invalid_response" && error.status === 200);
  await assert.rejects(requestJson("/books"), (error: unknown) =>
    error instanceof ApiError && error.code === "http_500" && error.retryable);
});

test("void and blob requests expose server failures and return response bodies", async (context) => {
  const originalFetch = globalThis.fetch;
  const replies = [
    new Response(null, { status: 204 }),
    new Response("image-bytes", { status: 200, headers: { "content-type": "image/png" } }),
    new Response('{"detail":"book removed"}', { status: 404 }),
  ];
  globalThis.fetch = (async () => replies.shift()!) as typeof fetch;
  context.after(() => { globalThis.fetch = originalFetch; });
  await requestVoid("/book/1");
  assert.equal(await (await requestBlob("/book/cover")).text(), "image-bytes");
  await assert.rejects(requestVoid("/book/1"), (error: unknown) =>
    error instanceof ApiError && error.message === "book removed" &&
    error.code === "http_404" && !error.retryable);
});

test("network loss and cancellation become distinct public API errors", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => { globalThis.fetch = originalFetch; });
  globalThis.fetch = (async () => { throw new Error("socket closed"); }) as typeof fetch;
  await assert.rejects(requestJson("/books"), (error: unknown) =>
    error instanceof ApiError && error.code === "network_error" && error.retryable);
  globalThis.fetch = (async () => { throw new DOMException("Aborted", "AbortError"); }) as typeof fetch;
  await assert.rejects(requestBlob("/books"), (error: unknown) =>
    error instanceof ApiError && error.code === "request_aborted" &&
    error.message === "Request was cancelled" && !error.retryable);
});

test("temporary unavailability is retried, and an aborted wait rejects with its reason", async (context) => {
  const originalFetch = globalThis.fetch;
  const originalRandom = Math.random;
  let calls = 0;
  globalThis.fetch = (async () => {
    calls++;
    return new Response(null, { status: calls === 1 ? 503 : 200,
      headers: calls === 1 ? { "retry-after": "1" } : {} });
  }) as typeof fetch;
  Math.random = () => 0;
  context.after(() => {
    globalThis.fetch = originalFetch;
    Math.random = originalRandom;
  });
  assert.equal(asksToComeBack(new Response(null, { status: 503, headers: { "retry-after": "2" } })), true);
  assert.equal(asksToComeBack(new Response(null, { status: 503 })), false);
  assert.equal(spread(1000), 800);
  const response = await fetchList("/books");
  assert.equal(response.status, 200);
  assert.equal(calls, 2);

  const controller = new AbortController();
  const stopped = wait(10_000, controller.signal);
  controller.abort(new Error("navigation away"));
  await assert.rejects(stopped, (error: unknown) =>
    error instanceof Error && error.message === "navigation away");
});
