// Modified by the Gradus project, 2026.
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  fetchAuthStatus,
  invalidateAuthStatusCache,
} from "@/lib/auth";
import { recoveryPrincipal } from "@/core/account/recovery-principal";

describe("fetchAuthStatus single-flight cache", () => {
  afterEach(() => {
    invalidateAuthStatusCache();
    vi.unstubAllGlobals();
  });

  it("shares concurrent and near-term status reads", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          enabled: true,
          authenticated: true,
          role: "admin",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const [first, second] = await Promise.all([
      fetchAuthStatus(),
      fetchAuthStatus(),
    ]);
    const cached = await fetchAuthStatus();

    expect(first?.role).toBe("admin");
    expect(second).toEqual(first);
    expect(cached).toEqual(first);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("can be invalidated after an auth mutation", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ enabled: false, authenticated: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await fetchAuthStatus();
    invalidateAuthStatusCache();
    await fetchAuthStatus();

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it.each([
    ["the connection is lost", () => Promise.reject(new TypeError("offline")), "user:u1"],
    ["the server is down", async () => new Response("", { status: 502 }), "user:u1"],
    ["the server refuses to tell", async () => new Response("", { status: 403 }), null],
  ])("settles whose page this is when %s", async (_case, answer, principal) => {
    const status = { enabled: true, authenticated: true, user_id: "u1" };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(status)));
    vi.stubGlobal("fetch", fetchMock);
    vi.useFakeTimers();
    await fetchAuthStatus();
    vi.advanceTimersByTime(6_000);
    fetchMock.mockImplementation(answer);
    expect(await fetchAuthStatus()).toBeNull();
    vi.useRealTimers();
    expect(recoveryPrincipal()).toBe(principal);
  });
});
