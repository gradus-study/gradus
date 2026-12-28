// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Course session_meta frames do not refresh the sidebar.
 *
 * Probe: useChatStateAdapter().sidebarRefreshToken (ChatStateAdapter.tsx). A session_meta frame with only a title
 * bumps it (BUMP_SIDEBAR_REFRESH, line ~2310). The control case below proves the probe moves, so the course frames
 * are judged against a working signal. The transport is mocked; the frames are driven through the provider.
 */
import { StrictMode } from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ChatStateAdapterProvider, useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";

initI18n("zh");

const transport = vi.hoisted(() => {
  type Emit = (event: Record<string, unknown>) => void;
  const state: { emit: Emit | undefined } = { emit: undefined };
  class MockUnifiedTurnClient {
    constructor(emit: Emit) {
      state.emit = emit;
    }
    connect(): void {}
    setResumeState(): void {}
    disconnect(): void {}
    send(): void {}
    sendAwaitingAck(): Promise<boolean> {
      return Promise.resolve(true);
    }
  }
  return { state, MockUnifiedTurnClient };
});
const NOW = Date.UTC(2026, 0, 2, 3, 4, 5);

vi.mock("@/core/turn/UnifiedTurnClient", () => ({
  UnifiedTurnClient: transport.MockUnifiedTurnClient,
}));

function Harness() {
  const chat = useChatStateAdapter();
  return (
    <>
      <span data-testid="token">{String(chat.sidebarRefreshToken)}</span>
      <button type="button" onClick={() => void chat.sendMessage("你好")}>
        start
      </button>
    </>
  );
}

function tokenNow(): number {
  return Number(screen.getByTestId("token").textContent);
}

function emit(event: Record<string, unknown>): void {
  act(() => {
    transport.state.emit?.({ turn_id: "turn_1", seq: 1, timestamp: NOW / 1000, content: "", source: "turn_runtime", stage: "", ...event });
  });
}

const courseMeta = {
  type: "session_meta",
  metadata: {
    tm_course: {
      schema: "deeptutor.session_course.v1",
      status: "bound",
      course_id: "crs_1",
      canonical_name: "线性代数",
      discipline: "math",
      binding_id: "bind_1",
      confirmed: true,
    },
  },
};

beforeEach(() => {
  transport.state.emit = undefined;
});

describe("course frames do not bump the sidebar", () => {
  it("control: a title-only session_meta frame does bump the sidebar token", async () => {
    render(
      <StrictMode>
        <ChatStateAdapterProvider>
          <Harness />
        </ChatStateAdapterProvider>
      </StrictMode>,
    );
    await userEvent.click(screen.getByRole("button", { name: "start" }));
    expect(transport.state.emit).toBeDefined();
    const before = tokenNow();
    emit({ type: "session_meta", metadata: { title: "" } });
    expect(tokenNow()).toBe(before + 1);
  });

  it("tm_course frame leaves the sidebar token unchanged", async () => {
    render(
      <StrictMode>
        <ChatStateAdapterProvider>
          <Harness />
        </ChatStateAdapterProvider>
      </StrictMode>,
    );
    await userEvent.click(screen.getByRole("button", { name: "start" }));
    const before = tokenNow();
    emit(courseMeta);
    expect(tokenNow()).toBe(before);
  });

  it("tm_course_proposal_update frame leaves the sidebar token unchanged", async () => {
    render(
      <StrictMode>
        <ChatStateAdapterProvider>
          <Harness />
        </ChatStateAdapterProvider>
      </StrictMode>,
    );
    await userEvent.click(screen.getByRole("button", { name: "start" }));
    const before = tokenNow();
    emit({
      type: "session_meta",
      metadata: {
        tm_course_proposal_update: { proposal_id: "prop_1", suggested_name: "线性代数", suggested_discipline: "math" },
      },
    });
    expect(tokenNow()).toBe(before);
  });

  it("a combined course frame leaves the sidebar token unchanged", async () => {
    render(
      <StrictMode>
        <ChatStateAdapterProvider>
          <Harness />
        </ChatStateAdapterProvider>
      </StrictMode>,
    );
    await userEvent.click(screen.getByRole("button", { name: "start" }));
    const before = tokenNow();
    emit({
      type: "session_meta",
      metadata: {
        ...courseMeta.metadata,
        tm_course_proposal_update: { proposal_id: "prop_1", suggested_name: "线性代数", suggested_discipline: "" },
      },
    });
    expect(tokenNow()).toBe(before);
  });
});
