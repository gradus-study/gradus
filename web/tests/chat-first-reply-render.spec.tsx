// MIT-licensed project file (not derived from DeepTutor sources).
import { render } from "@testing-library/react";
import { Suspense } from "react";
import { expect, it, vi } from "vitest";

import { ChatMessageList } from "@/features/chat/messages";
import { initI18n } from "@/i18n/init";

// Next builds swap in this version, which suspends instead of rendering nothing.
vi.mock("next/dynamic", async () => {
  const { default: loaded } = await import("next/dist/shared/lib/app-dynamic");
  return { default: (loaded as unknown as { default?: unknown }).default ?? loaded };
});

initI18n("en");

it("shows the first reply without suspending the page around it", () => {
  const blanked = vi.fn();
  const BlankPage = () => {
    blanked();
    return null;
  };
  render(
    <Suspense fallback={<BlankPage />}>
      <ChatMessageList
        messages={[
          { id: 1, role: "user", content: "Question", parentMessageId: null },
          { id: 2, role: "assistant", content: "Reply", parentMessageId: 1 },
        ]}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />
    </Suspense>,
  );
  expect(blanked).not.toHaveBeenCalled();
});
