// MIT-licensed project file (not derived from DeepTutor sources).
import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/core/turn/UnifiedTurnClient", () => ({
  UnifiedTurnClient: class {
    connect() {}
    disconnect() {}
    setResumeState() {}
  },
}));

import { ChatRuntimeProvider } from "@/features/chat/ChatRuntimeProvider";

describe("ChatRuntimeProvider", () => {
  beforeEach(() => {
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("throws when nested inside another ChatRuntimeProvider", () => {
    expect(() =>
      render(
        <ChatRuntimeProvider>
          <ChatRuntimeProvider>
            <div />
          </ChatRuntimeProvider>
        </ChatRuntimeProvider>,
      ),
    ).toThrow(/cannot be nested/i);
  });
});
