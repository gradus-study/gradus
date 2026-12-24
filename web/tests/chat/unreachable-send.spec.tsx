// MIT-licensed project file (not derived from DeepTutor sources).
// A message that never reached the server leaves the library chosen for it in
// the composer. The real page, chat state and turn client run here over a
// socket that does not connect.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { notify } from "@/lib/notifications";
import { updateRecoveryPrincipal } from "@/lib/recovery-principal";

initI18n("en");

vi.mock("@/lib/page-build", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/page-build")>()),
  newerBuild: async () => "new",
}));
vi.mock("@/features/chat/controllers/useChatRouteSession", () => {
  const router = { push: vi.fn(), replace: vi.fn() };
  return { useChatRouteSession: () => ({ sessionId: null, router }) };
});
vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/chat",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("@/context/AppShellContext", () => ({
  useAppShell: () => ({ setActiveSessionId: vi.fn(), language: "en" }),
}));
vi.mock("@/hooks/useChatWorkspaces", () => ({
  useChatWorkspaces: () => ({ workspaces: [], error: "" }),
}));
vi.mock("@/features/knowledge/api/catalog", () => ({
  listKnowledgeBases: async () => [{ name: "calculus" }],
}));
vi.mock("@/lib/notifications", () => ({ notify: vi.fn() }));
vi.mock("@/components/chat/home/ChatComposer", () => ({
  default: (props: {
    selectedKnowledgeBases: string[];
    onToggleKB?: (name: string) => void;
    onSend: (content: string) => void;
  }) => (
    <div data-main-composer>
      <output>{props.selectedKnowledgeBases.join()}</output>
      <button onClick={() => props.onToggleKB?.("calculus")}>Choose library</button>
      <button data-send-message onClick={() => props.onSend("Explain limits")}>
        Send
      </button>
    </div>
  ),
}));

const { default: ChatWorkspace } = await import("@/features/chat/components/ChatWorkspace");

const reload = vi.fn();
let hidden = false;

const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
async function leave() {
  hidden = true;
  await act(async () => void document.dispatchEvent(new Event("visibilitychange")));
  await pass(60_000);
}

beforeEach(() => {
  vi.useFakeTimers();
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  hidden = false;
  reload.mockClear();
  vi.mocked(notify).mockClear();
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  vi.stubGlobal("fetch", async () => Response.json({}));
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
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function openPage() {
  render(
    <ChatStateAdapterProvider>
      <ChatWorkspace />
    </ChatStateAdapterProvider>,
  );
  await pass(1_000);
}

it("keeps the page, and the library chosen for a message that could not be sent", async () => {
  await openPage();
  fireEvent.click(screen.getByText("Choose library"));
  await pass(0);
  fireEvent.click(screen.getByText("Send"));
  await pass(20_000);
  // The connection gives up before the send does, which alone marks it unsent.
  expect(vi.mocked(notify).mock.calls[0]?.[0]).toMatch(/^Connection lost/);
  expect(screen.getByText("calculus", { selector: "output" })).toBeVisible();
  await leave();
  expect(reload).not.toHaveBeenCalled();
});

it("reloads the same page when the learner has not touched it", async () => {
  await openPage();
  await leave();
  expect(reload).toHaveBeenCalledTimes(1);
});
