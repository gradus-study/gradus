// Modified by the Gradus project, 2026.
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

async function renderComposer(persona = true) {
  const onSend = vi.fn();
  const onOpenPersonaSelector = vi.fn();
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
      onSelectQuestionBankPicker={vi.fn()}
      onSelectPersonaPicker={vi.fn()}
      onOpenPersonaSelector={persona ? onOpenPersonaSelector : undefined}
    />,
  );
  return { input: await waitForComposerEditor(), onSend, onOpenPersonaSelector };
}

it("lists only persona and opens its selector without sending command text", async () => {
  const { input, onSend, onOpenPersonaSelector } = await renderComposer();
  replaceComposerText(input, "/");
  const commands = within(screen.getByRole("listbox", { name: "Commands" }));
  expect(commands.getAllByRole("option")).toHaveLength(1);
  expect(commands.getByRole("option", { name: /\/persona/ })).toBeInTheDocument();
  fireEvent.keyDown(input, { key: "ArrowDown" });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onOpenPersonaSelector).toHaveBeenCalledOnce();
  expect(onSend).not.toHaveBeenCalled();
  expect(composerText(input)).toBe("");
});

it("filters persona at the start of the composer and closes with Escape", async () => {
  const { input } = await renderComposer();
  replaceComposerText(input, "/per");
  expect(screen.getByRole("option", { name: /\/persona/ })).toBeInTheDocument();
  fireEvent.keyDown(input, { key: "Escape" });
  expect(screen.queryByRole("listbox", { name: "Commands" })).not.toBeInTheDocument();
  replaceComposerText(input, "Please /persona");
  expect(screen.queryByRole("listbox", { name: "Commands" })).not.toBeInTheDocument();
});

it("hides the command on surfaces without a session persona selector", async () => {
  const { input } = await renderComposer(false);
  replaceComposerText(input, "/");
  expect(screen.queryByRole("listbox", { name: "Commands" })).not.toBeInTheDocument();
});
