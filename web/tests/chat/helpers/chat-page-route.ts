// MIT-licensed project file (not derived from DeepTutor sources).
// The address bar of the chat page, for the `next/navigation` and `next/dynamic` boundaries that
// a test file replaces. Kept apart from the page so that those replacements load nothing of it.
import { vi } from "vitest";

export const route = { pathname: "/chat", search: "" };

export const router = { push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() };

export async function chatNavigation(importOriginal: <T>() => Promise<T>) {
  const actual = await importOriginal<typeof import("next/navigation")>();
  return {
    ...actual,
    useRouter: () => router,
    usePathname: () => route.pathname,
    useSearchParams: () => new URLSearchParams(route.search),
  };
}

/** Next resolves `next/dynamic` to its App Router build for the app; the default one would hand
 *  the page a `retry()` in place of a lazily loaded panel's ref. */
export async function appDynamic() {
  const { default: loaded } = await import("next/dist/shared/lib/app-dynamic");
  return { default: (loaded as unknown as { default?: unknown }).default ?? loaded };
}
