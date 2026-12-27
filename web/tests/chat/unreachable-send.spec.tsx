// MIT-licensed project file (not derived from DeepTutor sources).
// A message that never reached the server leaves the library chosen for it in
// the composer. The real page, chat state and turn client run here over a
// socket that does not connect.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { invalidateClientCache } from "@/core/client-cache";
import { subscribeNotifications, type Notification } from "@/lib/notifications";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
} from "@/tests/helpers/boundary";
import { replaceComposerText } from "../helpers/composer-editor";

initI18n("en");

// Set before importing ChatWorkspace so `PAGE_BUILD` in `lib/page-build` sees an older build.
vi.hoisted(() => {
  process.env.NEXT_PUBLIC_BUILD_ID = "old";
});

vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/chat",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("next/dynamic", () => ({ default: () => () => null }));

const { default: ChatWorkspace } = await import("@/features/chat/components/ChatWorkspace");

const reload = vi.fn();
let hidden = false;
let notifications: Notification[] = [];
let unsubscribeNotifications: (() => void) | undefined;

const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
async function leave() {
  hidden = true;
  await act(async () => void document.dispatchEvent(new Event("visibilitychange")));
  await pass(60_000);
}

beforeEach(() => {
  vi.useFakeTimers();
  invalidateClientCache("");
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/chat");
  hidden = false;
  reload.mockClear();
  notifications = [];
  unsubscribeNotifications = subscribeNotifications((n) => notifications.push(n));
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  stubFetch((request) => {
    if (request.pathname === "/build-id") {
      return jsonResponse({ build: "new" });
    }
    if (request.pathname === "/api/knowledge-bases/list") {
      return jsonResponse([{ name: "calculus" }]);
    }
    if (request.pathname === "/api/settings/workspace/registrations") {
      return jsonResponse({ workspaces: [] });
    }
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({ enabled: false, authenticated: true });
    }
    return undefined;
  });
  vi.stubGlobal("location", { ...window.location, reload });
  vi.stubGlobal(
    "WebSocket",
    class extends EventTarget {
      static OPEN = 1;
      readyState = 0;
      onclose: ((event: Event) => void) | null = null;
      constructor() {
        super();
        setTimeout(() => {
          this.readyState = 3;
          const event = new CloseEvent("close", { code: 1006 });
          this.onclose?.(event);
          this.dispatchEvent(event);
        }, 0);
      }
      send() {}
      close() {}
    },
  );
});
afterEach(() => {
  unsubscribeNotifications?.();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function openPage() {
  render(
    <AppShellTestProvider>
      <ChatStateAdapterProvider>
        <ChatWorkspace />
      </ChatStateAdapterProvider>
    </AppShellTestProvider>,
  );
  await pass(1_000);
}

it("keeps the page, and the library chosen for a message that could not be sent", async () => {
  await openPage();
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Knowledge bases/ }));
  fireEvent.click(screen.getByRole("menuitemcheckbox", { name: "calculus" }));
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  await pass(0);
  const textbox = screen.getByRole("textbox");
  await act(async () => replaceComposerText(textbox, "Explain limits"));
  fireEvent.keyDown(textbox, { key: "Enter" });
  await pass(20_000);
  expect(notifications[0]?.message).toMatch(/^Couldn't reach the server/);
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Knowledge bases/ }));
  expect(screen.getByRole("menuitemcheckbox", { name: "calculus" })).toHaveAttribute(
    "aria-checked",
    "true",
  );
  await leave();
  expect(reload).not.toHaveBeenCalled();
});

it("reloads the same page when the learner has not touched it", async () => {
  await openPage();
  await leave();
  expect(reload).toHaveBeenCalledTimes(1);
});
