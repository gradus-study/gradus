// MIT-licensed project file (not derived from DeepTutor sources).
import type { ReactNode } from "react";
import { vi } from "vitest";
import { AppShellContext } from "@/context/AppShellContext";

export interface RecordedFetch {
  method: string;
  url: string;
  pathname: string;
  searchParams: URLSearchParams;
  body: string | FormData | null;
  json(): unknown;
  headers: Headers;
}

export type FetchHandler = (
  request: RecordedFetch,
) => Response | undefined | Promise<Response | undefined>;

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/**
 * Stub `globalThis.fetch` at the HTTP boundary and record every call.
 *
 * Returning `undefined` from `handler` falls back to an empty JSON response
 * (`200 {}`) so passive background probes do not break unrelated assertions.
 */
export function stubFetch(handler: FetchHandler) {
  const calls: RecordedFetch[] = [];
  const fetchSpy = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const rawUrl =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.toString()
            : input.url;
      const parsed = new URL(rawUrl, "http://localhost");
      const method = (
        init?.method ??
        (input instanceof Request ? input.method : "GET")
      ).toUpperCase();
      const rawBody = init?.body ?? null;
      const body =
        typeof rawBody === "string" || rawBody instanceof FormData
          ? rawBody
          : rawBody != null
            ? String(rawBody)
            : null;
      const headers = new Headers(
        init?.headers ?? (input instanceof Request ? input.headers : undefined),
      );
      const record: RecordedFetch = {
        method,
        url: rawUrl,
        pathname: parsed.pathname,
        searchParams: parsed.searchParams,
        body,
        json() {
          return typeof body === "string" && body ? JSON.parse(body) : null;
        },
        headers,
      };
      calls.push(record);
      const response = await handler(record);
      return response ?? jsonResponse({});
    },
  );
  vi.stubGlobal("fetch", fetchSpy);
  return { calls, fetchSpy };
}

type AppShellValue = NonNullable<
  React.ContextType<typeof AppShellContext>
>;

/**
 * Wraps a component in the real `AppShellContext.Provider` with no-op defaults,
 * avoiding a module-level `vi.mock('@/context/AppShellContext')`.
 */
export function AppShellTestProvider({
  children,
  value,
}: {
  children: ReactNode;
  value?: Partial<AppShellValue>;
}) {
  const merged: AppShellValue = {
    theme: "light",
    setTheme: vi.fn(),
    language: "en",
    languageReady: true,
    setLanguage: vi.fn(),
    activeSessionId: null,
    setActiveSessionId: vi.fn(),
    sidebarCollapsed: false,
    setSidebarCollapsed: vi.fn(),
    sidebarAutoCollapsed: false,
    setSidebarAutoCollapsed: vi.fn(),
    codeBlockTheme: "github-dark",
    setCodeBlockTheme: vi.fn(),
    codeBlockShowLineNumbers: false,
    setCodeBlockShowLineNumbers: vi.fn(),
    codeBlockWrapLongLines: true,
    setCodeBlockWrapLongLines: vi.fn(),
    ...value,
  };
  return (
    <AppShellContext.Provider value={merged}>
      {children}
    </AppShellContext.Provider>
  );
}
