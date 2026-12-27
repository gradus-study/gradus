// Modified by the Gradus project, 2026.
import { render, screen } from "@testing-library/react";
import { useEffect } from "react";
import { describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({ mounts: 0 }));

vi.mock("@/features/chat/components/ChatWorkspace", () => ({
  default: function WorkspaceMountProbe() {
    useEffect(() => {
      state.mounts += 1;
    }, []);
    return <div data-testid="chat-workspace-shell" />;
  },
}));

import ChatLayout from "@/app/(workspace)/chat/layout";
import ChatPage from "@/app/(workspace)/chat/page";
import ChatSessionPage from "@/app/(workspace)/chat/[sessionId]/page";

describe("chat workspace route layout", () => {
  it("keeps one ChatWorkspace mounted across root and session routes", () => {
    state.mounts = 0;
    const { rerender, container } = render(
      <ChatLayout>
        <ChatPage />
      </ChatLayout>,
    );
    const workspace = screen.getByTestId("chat-workspace-shell");
    expect(state.mounts).toBe(1);
    expect(container.children).toHaveLength(1);

    rerender(
      <ChatLayout>
        <ChatSessionPage />
      </ChatLayout>,
    );
    expect(screen.getByTestId("chat-workspace-shell")).toBe(workspace);
    expect(state.mounts).toBe(1);
    expect(container.children).toHaveLength(1);
  });
});
