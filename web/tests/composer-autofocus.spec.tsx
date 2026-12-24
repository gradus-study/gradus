// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * A new conversation puts the caret in the composer: on mount, and again if
 * the lazy CodeMirror editor replaces the fallback textarea after that.
 */
import { createRef } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { ComposerInput } from "@/components/chat/home/ComposerInput";
import { initI18n } from "@/i18n/init";

initI18n("en");

const noop = vi.fn();

it("focuses the composer when a new conversation mounts", async () => {
  render(
    <ComposerInput
      ref={{ current: null }}
      textareaRef={createRef<HTMLElement>()}
      autoFocus
      canSendEmpty={false}
      onSend={noop}
      onInputChange={noop}
      onPaste={noop}
      selectedCounts={{
        attachments: 0,
        knowledge: 0,
        chatHistory: 0,
        myAgents: 0,


        questionBank: 0,
        persona: 0,
      }}
      knowledgeAvailable={false}
      personaAvailable={false}
      onSelectAttach={noop}

      onSelectHistoryPicker={noop}
      onSelectQuestionBankPicker={noop}
      onSelectPersonaPicker={noop}
    />,
  );
  await waitFor(() => expect(screen.getByRole("textbox")).toHaveFocus());
});
