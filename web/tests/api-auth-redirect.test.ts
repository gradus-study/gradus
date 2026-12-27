// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";

// Every unauthorized response redirects unless the caller handles it inline.

let apiModulePromise: Promise<typeof import("@/core/http/client")> | null = null;

async function loadApiModule(): Promise<typeof import("@/core/http/client")> {
  apiModulePromise ??= import("@/core/http/client");
  return apiModulePromise;
}

// Install a fake `window` whose `location.href` assignment is recorded instead
// of triggering a real navigation, so we can assert whether apiFetch redirected.
function installWindow(
  pathname: string,
  search = "",
  hash = "",
): {
  redirectedTo: () => string | null;
} {
  let redirect: string | null = null;
  const location = { pathname, search, hash, href: "" };
  Object.defineProperty(location, "href", {
    get: () => redirect ?? "",
    set: (value: string) => {
      redirect = value;
    },
    configurable: true,
  });
  (globalThis as { window?: unknown }).window = { location };
  return { redirectedTo: () => redirect };
}

function clearWindow(): void {
  delete (globalThis as { window?: unknown }).window;
}

// Replace global fetch with one that always yields the given response.
function stubFetch(response: Response): () => void {
  const original = globalThis.fetch;
  (globalThis as { fetch: typeof fetch }).fetch = async () => response;
  return () => {
    (globalThis as { fetch: typeof fetch }).fetch = original;
  };
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

// Let pending microtasks run so apiFetch's async body reaches the redirect
// branch. The call itself must NOT be awaited there: on redirect apiFetch
// returns a promise that never resolves.
function tick(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

test("apiFetch redirects to /login on 401 before auth status is loaded", async () => {
  const { apiFetch } = await loadApiModule();
  const win = installWindow("/notebooks/notes-1", "?record=record-2", "#notes");
  const restore = stubFetch(jsonResponse(401, { detail: "unauthorized" }));
  try {
    // Do not await: apiFetch returns a never-resolving promise once it redirects.
    void apiFetch("http://localhost:8001/api/knowledge-bases");
    await tick();
    assert.equal(
      win.redirectedTo(),
      "/login?next=%2Fnotebooks%2Fnotes-1%3Frecord%3Drecord-2%23notes",
    );
  } finally {
    restore();
    clearWindow();
  }
});

test("apiFetch redirects subsequent unauthorized requests too", async () => {
  const { apiFetch } = await loadApiModule();
  const win = installWindow("/dashboard");
  const restore = stubFetch(jsonResponse(401, { detail: "unauthorized" }));
  try {
    void apiFetch("http://localhost:8001/api/knowledge-bases");
    await tick();
    assert.equal(win.redirectedTo(), "/login?next=%2Fdashboard");
  } finally {
    restore();
    clearWindow();
  }
});

test("apiFetch does NOT redirect on 401 when skipAuthRedirect is set", async () => {
  const { apiFetch } = await loadApiModule();
  const win = installWindow("/login");
  const restore = stubFetch(
    jsonResponse(401, { detail: "Incorrect username or password" }),
  );
  try {
    const res = await apiFetch("http://localhost:8001/api/auth/status", {
      skipAuthRedirect: true,
    });
    assert.equal(res.status, 401);
    assert.equal(win.redirectedTo(), null);
    const data = (await res.json()) as { detail?: string };
    assert.equal(data.detail, "Incorrect username or password");
  } finally {
    restore();
    clearWindow();
  }
});

test("apiFetch passes successful responses through without redirecting", async () => {
  const { apiFetch } = await loadApiModule();
  const win = installWindow("/dashboard");
  const restore = stubFetch(jsonResponse(200, { ok: true }));
  try {
    const res = await apiFetch("http://localhost:8001/api/auth/status");
    assert.equal(res.status, 200);
    assert.equal(win.redirectedTo(), null);
  } finally {
    restore();
    clearWindow();
  }
});
