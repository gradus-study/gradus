// Modified by the Gradus project, 2026.
import { act, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ChatLayout from "@/app/(workspace)/chat/layout";
import ChatPage from "@/app/(workspace)/chat/page";
import ChatSessionPage from "@/app/(workspace)/chat/[sessionId]/page";
import { ChatRuntimeProvider } from "@/features/chat";
import { initI18n } from "@/i18n/init";
import { AppShellTestProvider, jsonResponse, stubFetch } from "@/tests/helpers/boundary";
import { installBrowserDatabase } from "@/tests/helpers/browser-database";

const route = vi.hoisted(() => ({ pathname: "/chat" }));

vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => route.pathname,
  useSearchParams: () => new URLSearchParams(""),
  useParams: () => ({}),
}));

// Next resolves `next/dynamic` to its App Router build for files under app/;
// the default one would swallow refs to lazily loaded panels.
vi.mock("next/dynamic", async () => {
  const { default: loaded } = await import("next/dist/shared/lib/app-dynamic");
  return { default: (loaded as unknown as { default?: unknown }).default ?? loaded };
});

initI18n("en");

function Shell({ children }: { children: ReactNode }) {
  return (
    <AppShellTestProvider>
      <ChatRuntimeProvider>{children}</ChatRuntimeProvider>
    </AppShellTestProvider>
  );
}

beforeEach(() => {
  route.pathname = "/chat";
  installBrowserDatabase();
  // Other background reads get an empty answer; this test is about what stays mounted.
  stubFetch((request) =>
    request.pathname === "/api/auth/status"
      ? jsonResponse({ enabled: true, authenticated: true, user_id: "u1", username: "learner" })
      : undefined,
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("chat workspace route layout", () => {
  it("keeps one ChatWorkspace mounted across root and session routes", async () => {
    const view = render(
      <Shell>
        <ChatLayout>
          <ChatPage />
        </ChatLayout>
      </Shell>,
    );
    await act(async () => undefined);
    const composer = await screen.findByRole("textbox");
    const rendered = [...view.container.children];

    route.pathname = "/chat/s1";
    view.rerender(
      <Shell>
        <ChatLayout>
          <ChatSessionPage />
        </ChatLayout>
      </Shell>,
    );
    await act(async () => undefined);
    // The same DOM nodes: the workspace and its composer survived the route
    // change, and the session page added nothing beside them.
    expect(screen.getByRole("textbox")).toBe(composer);
    expect([...view.container.children]).toEqual(rendered);
    rendered.forEach((node, index) => expect(view.container.children[index]).toBe(node));
  });
});
