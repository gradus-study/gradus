// Modified by the Gradus project, 2026.
import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { StreamEvent } from "@/core/turn/protocol";
import { StreamingStatus } from "@/features/chat/trace";
import { initI18n } from "@/i18n/init";

initI18n("en");

const NOW = Date.UTC(2026, 11, 27, 3, 4, 5) / 1000;
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW * 1000);
});
afterEach(() => vi.useRealTimers());

describe("chat activity status", () => {
  it("keeps answer streaming inside the existing exploration surface", () => {
    const events = [
      {
        type: "content",
        stage: "responding",
        content: "Partial answer",
        timestamp: NOW,
      },
    ] as StreamEvent[];

    render(
      <StreamingStatus
        events={events}
        isStreaming
        content="Partial answer"
      />,
    );

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Gradus Exploring");
    expect(status).not.toHaveTextContent("Responding");
  });

  it("keeps the row on a finished turn that produced only a trace", () => {
    // A turn can run tools and end without a user-facing answer (a rejected
    // capability finish, for one). The row is the only way to open that
    // trace, so hiding it makes the whole turn look like it never ran.
    const events = [
      {
        type: "tool_call",
        stage: "exploring",
        content: "",
        timestamp: NOW,
      },
    ] as StreamEvent[];

    render(
      <StreamingStatus
        events={events}
        isStreaming={false}
        content=""
        expandable
        expanded={false}
        onToggle={() => {}}
      />,
    );

    // Expandable rows render as the disclosure button rather than a status
    // region, and carry the settled label.
    expect(screen.getByRole("button")).toHaveTextContent("Done");
  });

  it("shows the opaque reasoning-progress status until action starts", () => {
    const events = [
      {
        type: "progress",
        source: "chat",
        stage: "responding",
        content: "The model is still reasoning; it has not produced an answer or tool action yet.",
        metadata: {
          trace_kind: "reasoning_progress",
          call_id: "call-1",
          reasoning_chars: 120,
          elapsed_s: 15,
        },
        timestamp: NOW,
      },
    ] as StreamEvent[];

    const { rerender } = render(
      <StreamingStatus events={events} isStreaming content="" />,
    );

    expect(screen.getByRole("status")).toHaveTextContent(
      "Still reasoning before acting",
    );

    rerender(
      <StreamingStatus
        events={[
          ...events,
          {
            type: "content",
            source: "chat",
            stage: "responding",
            content: "Acting now",
            timestamp: NOW,
          },
        ] as StreamEvent[]}
        isStreaming
        content="Acting now"
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Gradus Exploring");
  });
});
