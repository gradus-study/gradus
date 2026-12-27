// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { fetchList } from "@/core/http/try-again";

const busy = () =>
  new Response('{"detail":"busy"}', { status: 503, headers: { "Retry-After": "1" } });
const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("asks again until the server knows what is in the list", async () => {
  fetchMock
    .mockResolvedValueOnce(busy())
    .mockResolvedValueOnce(busy())
    .mockResolvedValueOnce(Response.json(["model"]));
  const response = fetchList("/api/list");
  await vi.advanceTimersByTimeAsync(5_000);
  expect(await (await response).json()).toEqual(["model"]);
  expect(fetchMock).toHaveBeenCalledTimes(3);
});

it("gives the refusal back after a few attempts", async () => {
  fetchMock.mockImplementation(async () => busy());
  const response = fetchList("/api/list");
  await vi.advanceTimersByTimeAsync(60_000);
  expect((await response).status).toBe(503);
  expect(fetchMock).toHaveBeenCalledTimes(5);
});

it.each([200, 403, 500, 503])("takes any other answer at once (%s)", async (status) => {
  fetchMock.mockResolvedValue(new Response("[]", { status }));
  expect((await fetchList("/api/list")).status).toBe(status);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("stops waiting when the page no longer needs the list", async () => {
  fetchMock.mockImplementation(async () => busy());
  const controller = new AbortController();
  const response = fetchList("/api/list", { signal: controller.signal });
  const stopped = response.catch((error: unknown) => error);
  await vi.advanceTimersByTimeAsync(100);
  controller.abort();
  const error = await stopped;
  expect(error).toBeInstanceOf(Error);
  expect((error as Error).name).toBe("AbortError");
  expect((error as Error).message).toMatch(/abort/i);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});
