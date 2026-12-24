// MIT-licensed project file (not derived from DeepTutor sources).

import { createRef, type ComponentProps, type ComponentType } from "react";
import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { ComposerInput } from "@/components/chat/home/ComposerInput";
import { composerText, waitForComposerEditor } from "./helpers/composer-editor";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

type LeftoverHintProps = ComponentProps<typeof ComposerInput> & {
  placeholderCompletion?: string;
};

const LeftoverHintComposer = ComposerInput as unknown as ComponentType<LeftoverHintProps>;

async function renderComposer() {
  render(
    <LeftoverHintComposer
      textareaRef={createRef<HTMLElement>()}
      canSendEmpty={false}
      onSend={vi.fn()}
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
      placeholder="Ask anything"
      placeholderCompletion="Predicted next line"
      onSelectAttach={vi.fn()}

      onSelectHistoryPicker={vi.fn()}
      onSelectQuestionBankPicker={vi.fn()}
      onSelectPersonaPicker={vi.fn()}
    />,
  );
  return waitForComposerEditor();
}

it("ignores a leftover completion instead of overlaying a Tab hint", async () => {
  const input = await renderComposer();

  expect(screen.queryByText("Predicted next line")).toBeNull();
  expect(screen.queryByText(/Tab to complete/)).toBeNull();
  expect(input.getAttribute("aria-label")).toBe("Ask anything");

  fireEvent.keyDown(input, { key: "Tab" });
  expect(composerText(input)).toBe("");
});

it("has no ask-hint plumbing left in the web source", () => {
  const webRoot = path.resolve(__dirname, "..");
  const stale = /placeholderCompletion|inputPlaceholderCompletion|fetch(Session|Mastery|Reading)AskHint/;
  const offenders: string[] = [];
  const walk = (dir: string) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (entry.name === "node_modules" || entry.name === ".next") continue;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/\.(ts|tsx)$/.test(entry.name) && stale.test(fs.readFileSync(full, "utf8")))
        offenders.push(path.relative(webRoot, full));
    }
  };
  for (const dir of ["components", "features", "lib"]) walk(path.join(webRoot, dir));

  expect(offenders).toEqual([]);
});
