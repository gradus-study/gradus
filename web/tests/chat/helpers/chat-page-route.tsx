// MIT-licensed project file (not derived from DeepTutor sources).
// The address bar of the chat page, for the `next/navigation` and `next/dynamic` boundaries that
// a test file replaces. Kept apart from the page so that those replacements load nothing of it.
import { useSyncExternalStore } from "react";

const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};
const changed = () => listeners.forEach((listener) => listener());

/** Next patches the history: its hooks follow an address the page changes by itself. */
export function followHistory(): () => void {
  const { pushState, replaceState } = window.history;
  window.history.pushState = function (...args: Parameters<History["pushState"]>) {
    pushState.apply(this, args);
    changed();
  };
  window.history.replaceState = function (...args: Parameters<History["replaceState"]>) {
    replaceState.apply(this, args);
    changed();
  };
  return () => {
    window.history.pushState = pushState;
    window.history.replaceState = replaceState;
  };
}

/** The router goes where it is told; the chat page reads the new address. */
export const router = {
  push: (url: string) => window.history.pushState(null, "", url),
  replace: (url: string) => window.history.replaceState(null, "", url),
  prefetch: () => undefined,
  back: () => undefined,
  refresh: () => undefined,
};

let lastSearch: { text: string; params: URLSearchParams } | null = null;
/** The same object while the address stays, as Next gives it. */
function searchParams(text: string) {
  if (lastSearch?.text !== text) lastSearch = { text, params: new URLSearchParams(text) };
  return lastSearch.params;
}

export async function chatNavigation(importOriginal: <T>() => Promise<T>) {
  const actual = await importOriginal<typeof import("next/navigation")>();
  return {
    ...actual,
    useRouter: () => router,
    usePathname: () => useSyncExternalStore(subscribe, () => window.location.pathname),
    useSearchParams: () => searchParams(useSyncExternalStore(subscribe, () => window.location.search)),
  };
}

/** Next resolves `next/dynamic` to its App Router build for the app; the default one would hand
 *  the page a `retry()` in place of a lazily loaded panel's ref. */
export async function appDynamic() {
  const { default: loaded } = await import("next/dist/shared/lib/app-dynamic");
  return { default: (loaded as unknown as { default?: unknown }).default ?? loaded };
}
