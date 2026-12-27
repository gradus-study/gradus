// MIT-licensed project file (not derived from DeepTutor sources).
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import {
  CHAT_RESPONSE_TIMEOUT_STORAGE_KEY,
  MAX_CHAT_RESPONSE_TIMEOUT_SECONDS,
  MIN_CHAT_RESPONSE_TIMEOUT_SECONDS,
  RESPONSE_LANGUAGE_STORAGE_KEY,
} from "@/context/app-shell-storage";
import { AppShellProvider } from "@/context/AppShellContext";
import { ChatStateAdapterProvider, useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import GeneralSettingsSection from "@/features/settings/sections/GeneralSettingsSection";
import {
  SettingsProvider,
  defaultCatalog,
  useSettings,
} from "@/features/settings/store/SettingsStore";
import { UiSettingsProvider } from "@/features/settings/store/UiSettingsProvider";
import ChatResponseTimeoutSection from "@/components/settings/ChatResponseTimeoutSection";
import { InlineTextConfirmField } from "@/components/settings/InlineSettingField";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateLLMOptionsCache } from "@/lib/llm-options";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("en");

const mocks = vi.hoisted(() => ({
  chatRequests: [] as Record<string, unknown>[],
  settings: null as ReturnType<typeof useSettings> | null,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings/general",
}));

vi.mock("@/core/turn/UnifiedTurnClient", () => ({
  UnifiedTurnClient: class {
    connected = true;
    connect() {}
    disconnect() {}
    setResumeState() {}
    send(message: Record<string, unknown>) {
      mocks.chatRequests.push(message);
    }
  },
}));

function CaptureSettings() {
  const s = useSettings();
  React.useEffect(() => {
    mocks.settings = s;
  }, [s]);
  return null;
}

function ChatSendProbe() {
  const { sendMessage } = useChatStateAdapter();
  return <button onClick={() => sendMessage("Hello")}>Send probe</button>;
}

let serverUi: Record<string, unknown>;
let failUiPut: boolean;
let failTimeoutPut: boolean;
let fetchControl: ReturnType<typeof stubFetch>;

beforeEach(() => {
  // jsdom reports no window focus; a real page in the foreground has it.
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  localStorage.clear();
  invalidateAuthStatusCache();
  invalidateLLMOptionsCache();
  mocks.chatRequests.length = 0;
  mocks.settings = null;
  failUiPut = false;
  failTimeoutPut = false;
  serverUi = {
    theme: "snow",
    language: "en",
    response_language: "en",
    authenticated: true,
    language_configured: true,
    chat_response_timeout: 120,
  };
  fetchControl = stubFetch((request) => {
    if (request.pathname === "/api/auth/status") {
      return new Response(null, { status: 404 });
    }
    if (request.pathname === "/api/settings") {
      return jsonResponse({
        catalog: defaultCatalog(),
        ui: serverUi,
        editable: true,
      });
    }
    if (request.pathname === "/api/settings/ui") {
      if (request.method === "PUT") {
        if (failUiPut) {
          return jsonResponse({ detail: "UI preference rejected" }, 500);
        }
        serverUi = { ...serverUi, ...(request.json() as Record<string, unknown>) };
      }
      return jsonResponse(serverUi);
    }
    if (request.pathname === "/api/settings/chat-response-timeout" && request.method === "PUT") {
      if (failTimeoutPut) {
        return jsonResponse({ detail: "Timeout write rejected" }, 500);
      }
      serverUi = { ...serverUi, ...(request.json() as Record<string, unknown>) };
      return jsonResponse(serverUi);
    }
    if (request.pathname === "/api/system/status") {
      return jsonResponse({});
    }
    return undefined;
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("settings WYSIWYG flow", () => {
  it("saves response language immediately, updates chat requests, and persists across reload", async () => {
    const view = render(
      <AppShellProvider>
        <SettingsProvider>
          <UiSettingsProvider>
            <CaptureSettings />
            <GeneralSettingsSection />
            <ChatStateAdapterProvider>
              <ChatSendProbe />
            </ChatStateAdapterProvider>
          </UiSettingsProvider>
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(mocks.settings?.settingsLoading).toBe(false));
    expect(screen.queryByRole("button", { name: /Save draft/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /Apply changes/i })).toBeNull();

    const responseSelect = screen.getByRole("combobox", {
      name: "Model output language",
    });
    expect(responseSelect).toHaveValue("en");

    // Selecting "zh" immediately persists without clicking any toolbar button or showing Saved/Saving.
    fireEvent.change(responseSelect, { target: { value: "zh" } });
    await waitFor(() => expect(serverUi.response_language).toBe("zh"));
    expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe("zh");
    expect(screen.queryByText("Saved")).toBeNull();
    expect(screen.queryByText("Saving…")).toBeNull();

    // Sending a chat message immediately uses "zh".
    fireEvent.click(screen.getByRole("button", { name: "Send probe" }));
    const starts = mocks.chatRequests.filter((r) => r.type === "start_turn");
    expect(starts).toHaveLength(1);
    expect(starts[0].language).toBe("zh");

    // Failed dropdown save shows an error alert and reverts back to the server value ("zh").
    failUiPut = true;
    fireEvent.change(responseSelect, { target: { value: "ja" } });
    expect(await screen.findByRole("alert")).toBeTruthy();
    await waitFor(() => expect(responseSelect).toHaveValue("zh"));
    expect(serverUi.response_language).toBe("zh");
    failUiPut = false;

    // Unmount and remount to simulate browser reload; server value remains "zh".
    view.unmount();
    render(
      <AppShellProvider>
        <SettingsProvider>
          <UiSettingsProvider>
            <CaptureSettings />
            <GeneralSettingsSection />
          </UiSettingsProvider>
        </SettingsProvider>
      </AppShellProvider>,
    );
    await waitFor(() => expect(mocks.settings?.settingsLoading).toBe(false));
    expect(
      screen.getByRole("combobox", { name: "Model output language" }),
    ).toHaveValue("zh");
  });

  it("saves user timeout on blur or Enter without Apply/Cancel, validates and reverts on error or Esc", async () => {
    render(<ChatResponseTimeoutSection />);

    const timeoutInput = (await screen.findByRole("spinbutton", {
      name: "Timeout (seconds)",
    })) as HTMLInputElement;
    await waitFor(() => expect(timeoutInput).toBeEnabled());
    expect(timeoutInput.value).toBe("120");
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();

    const timeoutWrites = () =>
      fetchControl.calls.filter(
        (c) =>
          c.pathname === "/api/settings/chat-response-timeout" &&
          c.method === "PUT",
      );

    // Blurring or pressing Enter when value is unchanged sends no PUT request.
    fireEvent.focus(timeoutInput);
    fireEvent.blur(timeoutInput);
    fireEvent.keyDown(timeoutInput, { key: "Enter" });
    expect(timeoutWrites()).toHaveLength(0);

    // Typing never sends a PUT request and never shows Apply/Cancel buttons.
    fireEvent.change(timeoutInput, { target: { value: "180" } });
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(timeoutWrites()).toHaveLength(0);

    // Blurring after a valid edit sends one PUT and saves without showing Saved/Saving.
    await act(async () => {
      fireEvent.blur(timeoutInput);
    });
    await waitFor(() => expect(timeoutWrites()).toHaveLength(1));
    expect(serverUi.chat_response_timeout).toBe(180);
    expect(localStorage.getItem(CHAT_RESPONSE_TIMEOUT_STORAGE_KEY)).toBe("180");
    expect(screen.queryByText("Saved")).toBeNull();
    expect(screen.queryByText("Saving…")).toBeNull();

    // Pressing Escape restores server value without saving.
    fireEvent.change(timeoutInput, { target: { value: "200" } });
    fireEvent.keyDown(timeoutInput, { key: "Escape" });
    expect(timeoutInput.value).toBe("180");
    expect(timeoutWrites()).toHaveLength(1);

    // Validation failure on blur shows error reason, sends no PUT, and reverts to server value.
    const rangePattern = new RegExp(
      `Must be between ${MIN_CHAT_RESPONSE_TIMEOUT_SECONDS} and ${MAX_CHAT_RESPONSE_TIMEOUT_SECONDS}`,
    );
    fireEvent.change(timeoutInput, { target: { value: "5" } });
    fireEvent.blur(timeoutInput);
    expect(await screen.findByRole("alert")).toHaveTextContent(rangePattern);
    expect(timeoutInput.value).toBe("180");
    expect(timeoutWrites()).toHaveLength(1);

    // Pressing Escape clears the validation error alert.
    fireEvent.keyDown(timeoutInput, { key: "Escape" });
    expect(screen.queryByRole("alert")).toBeNull();

    // Validation failure on Enter also shows error reason, sends no PUT, and reverts.
    fireEvent.change(timeoutInput, { target: { value: "9999" } });
    fireEvent.keyDown(timeoutInput, { key: "Enter" });
    expect(await screen.findByRole("alert")).toHaveTextContent(rangePattern);
    expect(timeoutInput.value).toBe("180");
    expect(timeoutWrites()).toHaveLength(1);

    // Pressing Enter on valid value sends one PUT, saves, and a subsequent blur does not resend.
    fireEvent.change(timeoutInput, { target: { value: "240" } });
    await act(async () => {
      fireEvent.keyDown(timeoutInput, { key: "Enter" });
      fireEvent.blur(timeoutInput);
    });
    await waitFor(() => expect(timeoutWrites()).toHaveLength(2));
    expect(serverUi.chat_response_timeout).toBe(240);
    expect(localStorage.getItem(CHAT_RESPONSE_TIMEOUT_STORAGE_KEY)).toBe("240");
    expect(screen.queryByText("Saved")).toBeNull();
    fireEvent.blur(timeoutInput);
    expect(timeoutWrites()).toHaveLength(2);

    // Failed server write shows alert and reverts the input value back to the server value (240).
    failTimeoutPut = true;
    fireEvent.change(timeoutInput, { target: { value: "300" } });
    await act(async () => {
      fireEvent.blur(timeoutInput);
    });
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(timeoutInput.value).toBe("240");
    expect(serverUi.chat_response_timeout).toBe(240);
  });

  it("keeps Apply/Cancel confirmation mode on admin InlineTextConfirmField", async () => {
    const onCommit = vi.fn(async () => {});
    render(
      <InlineTextConfirmField
        ariaLabel="Provider address"
        value="https://api.example.com"
        onCommit={onCommit}
      />,
    );

    const input = screen.getByLabelText("Provider address") as HTMLInputElement;
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();

    // Typing and blurring in admin confirm mode keeps the draft and shows Apply/Cancel.
    fireEvent.change(input, { target: { value: "https://api.example.com/v2" } });
    fireEvent.blur(input);
    expect(onCommit).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Apply" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled();

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    });
    expect(onCommit).toHaveBeenCalledWith("https://api.example.com/v2");
    expect(screen.queryByText("Saved")).toBeNull();
  });
});
