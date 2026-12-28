import { vi } from "vitest";

// Mock factories must load this without importing the app that uses navigation.
export const nav = {
  kbName: null as string | null,
  search: "",
  pathname: "/knowledge-bases",
  replace: vi.fn(),
  push: vi.fn(),
};

export function navigationModule() {
  return {
    useRouter: () => ({ replace: nav.replace, push: nav.push }),
    usePathname: () => nav.pathname,
    useSearchParams: () => new URLSearchParams(nav.search),
    useParams: () => (nav.kbName ? { kbName: nav.kbName } : {}),
  };
}
