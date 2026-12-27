// MIT-licensed project file (not derived from DeepTutor sources).
import { createRef } from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { ComposerInput } from "@/components/chat/home/ComposerInput";
import {
  composerText,
  replaceComposerText,
  waitForComposerEditor,
} from "./helpers/composer-editor";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

async function renderComposer() {
  const onSelectAgentsPicker = vi.fn();
  const onSend = vi.fn();
  render(
    <ComposerInput
      textareaRef={createRef<HTMLElement>()}
      canSendEmpty={false}
      onSend={onSend}
      onInputChange={vi.fn()}
      onPaste={vi.fn()}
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
      onSelectAttach={vi.fn()}
      onSelectHistoryPicker={vi.fn()}
      onSelectAgentsPicker={onSelectAgentsPicker}
      onSelectQuestionBankPicker={vi.fn()}
      onSelectPersonaPicker={vi.fn()}
    />,
  );
  return { input: await waitForComposerEditor(), onSelectAgentsPicker, onSend };
}

it("opens the reference space on @ and picks imported conversations from it", async () => {
  const { input, onSelectAgentsPicker, onSend } = await renderComposer();
  replaceComposerText(input, "compare with @");
  const space = within(screen.getByRole("listbox", { name: "Reference space" }));
  fireEvent.click(space.getByRole("option", { name: /My Agents/ }));
  expect(onSelectAgentsPicker).toHaveBeenCalledOnce();
  expect(onSend).not.toHaveBeenCalled();
  expect(screen.queryByRole("listbox", { name: "Reference space" })).not.toBeInTheDocument();
  expect(composerText(input)).toBe("compare with");
});

it("closes the reference space with Escape and keeps the typed text", async () => {
  const { input } = await renderComposer();
  replaceComposerText(input, "@");
  expect(screen.getByRole("listbox", { name: "Reference space" })).toBeInTheDocument();
  fireEvent.keyDown(input, { key: "Escape" });
  expect(screen.queryByRole("listbox", { name: "Reference space" })).not.toBeInTheDocument();
  expect(composerText(input)).toBe("@");
});
