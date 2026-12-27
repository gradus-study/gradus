// Modified by the Gradus project, 2026.
import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ComponentProps, ReactNode } from "react";

import { initI18n } from "@/i18n/init";
import { SidebarShell } from "@/components/sidebar/SidebarShell";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateClientCache } from "@/core/client-cache";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const fixture = vi.hoisted(() => ({
  collapsed: false,
  push: vi.fn(),
  setCollapsed: vi.fn(),
}));

vi.mock("next/link", () => ({
  default: ({
    children,
    prefetch,
    ...props
  }: Omit<ComponentProps<"a">, "prefetch"> & {
    children?: ReactNode;
    prefetch?: boolean;
  }) => (
    <a data-prefetch={String(prefetch)} {...props}>
      {children}
    </a>
  ),
}));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/chat",
  useRouter: () => ({ push: fixture.push }),
}));
vi.mock("next/image", () => ({ default: () => null }));

beforeEach(() => {
  invalidateAuthStatusCache();
  invalidateClientCache("");
  stubFetch((request) => {
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({ enabled: false, authenticated: false });
    }
    if (request.pathname === "/api/settings/workspace/registrations") {
      return jsonResponse({ workspaces: [] });
    }
    return undefined;
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function expectSidebarLinksToDisablePrefetch() {
  const links = [
    ...document.querySelectorAll<HTMLAnchorElement>("a[data-prefetch]"),
  ];
  expect(links.length).toBeGreaterThan(0);
  for (const link of links) {
    expect(link).toHaveAttribute("data-prefetch", "false");
  }
}

it("disables viewport prefetch for expanded sidebar navigation", async () => {
  fixture.collapsed = false;
  render(
    <AppShellTestProvider
      value={{
        sidebarCollapsed: fixture.collapsed,
        setSidebarCollapsed: fixture.setCollapsed,
      }}
    >
      <SidebarShell />
    </AppShellTestProvider>,
  );
  await act(async () => {});

  expectSidebarLinksToDisablePrefetch();
});

it("disables viewport prefetch for collapsed sidebar navigation", async () => {
  fixture.collapsed = true;
  render(
    <AppShellTestProvider
      value={{
        sidebarCollapsed: fixture.collapsed,
        setSidebarCollapsed: fixture.setCollapsed,
      }}
    >
      <SidebarShell />
    </AppShellTestProvider>,
  );
  await act(async () => {});

  expectSidebarLinksToDisablePrefetch();
});
