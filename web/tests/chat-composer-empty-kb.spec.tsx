// Modified by the Gradus project, 2026.
import { useRef, useState } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Database, MessageSquare } from "lucide-react";

import ChatComposer from "@/components/chat/home/ChatComposer";
import type { CapabilityDef } from "@/features/capabilities/presentation";
import { installDraftStore, leaveDraftStore } from "./helpers/draft-store";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

// Drafts go to the real store, over a stand-in browser database.
beforeEach(() => void installDraftStore());
afterEach(async () => {
  await leaveDraftStore();
  vi.unstubAllGlobals();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const activeCap: CapabilityDef = {
  value: "",
  label: "Chat",
  description: "Flexible conversation with any tool",
  icon: MessageSquare,
  allowedTools: [],
};

function Harness({
  knowledgeBases = [],
  selectedKnowledgeBases = [],
}: {
  knowledgeBases?: { name: string }[];
  selectedKnowledgeBases?: string[];
}) {
  const [spaceOpen, setSpaceOpen] = useState(false);
  const composerRef = useRef<HTMLDivElement>(null);
  const capMenuRef = useRef<HTMLDivElement>(null);
  const capBtnRef = useRef<HTMLButtonElement>(null);
  const spaceMenuRef = useRef<HTMLDivElement>(null);
  const spaceBtnRef = useRef<HTMLButtonElement>(null);
  const dragCounter = useRef(0);

  return (
    <ChatComposer
      composerRef={composerRef}
      capMenuRef={capMenuRef}
      capBtnRef={capBtnRef}
      spaceMenuRef={spaceMenuRef}
      spaceBtnRef={spaceBtnRef}
      dragCounter={dragCounter}
      dragging={false}
      capMenuOpen={false}
      spaceMenuOpen={spaceOpen}
      hasMessages={false}
      attachments={[]}
      attachmentError={null}
      activeCap={activeCap}
      knowledgeBases={knowledgeBases}
      llmOptions={[]}
      activeLLMDefault={null}
      llmSelection={null}
      llmOptionsLoading={false}
      llmOptionsError={false}

      selectedHistorySessions={[]}
      selectedAgentSessions={[]}
      selectedQuestionEntries={[]}
      selectedPersona={null}
      selectedKnowledgeBases={selectedKnowledgeBases}
      isStreaming={false}
      capabilityNeedsConfig={false}
      capabilityConfigConfirmed={false}
      onRequestConfigConfirm={() => {}}
      capabilities={[activeCap]}
      onSetCapMenuOpen={() => {}}
      onSetSpaceMenuOpen={setSpaceOpen}
      onToggleKB={() => {}}
      onSelectLLM={() => {}}

      onSelectHistoryPicker={() => {}}
      onSelectAgentsPicker={() => {}}
      onSelectQuestionBankPicker={() => {}}
      onSelectPersonaPicker={() => {}}
      onClearPersona={() => {}}
      onSend={() => {}}
      onRemoveAttachment={() => {}}
      onRemoveHistory={() => {}}
      onRemoveAgent={() => {}}

      onRemoveQuestion={() => {}}
      onDragEnter={() => {}}
      onDragLeave={() => {}}
      onDragOver={() => {}}
      onDrop={() => {}}
      onPaste={() => {}}
      onAddFiles={() => {}}
      onRestoreAttachments={() => {}}
      onSelectCapability={() => {}}
      onCancelStreaming={() => {}}
    />
  );
}

it("keeps knowledge base entry available with 'No KB' summary when knowledge bases are empty", () => {
  render(<Harness knowledgeBases={[]} />);
  fireEvent.click(screen.getByRole("button", { name: "Resources" }));

  const kbButton = screen.getByRole("button", { name: /Knowledge.*No KB/ });
  expect(kbButton).toBeInTheDocument();

  fireEvent.click(kbButton);
  expect(screen.getByText("No knowledge bases available")).toBeInTheDocument();
  expect(screen.getByText("Create your first knowledge base")).toBeInTheDocument();
});

it("displays 'Default' summary and lists knowledge bases when configured", () => {
  render(<Harness knowledgeBases={[{ name: "Chemistry" }]} />);
  fireEvent.click(screen.getByRole("button", { name: "Resources" }));

  const kbButton = screen.getByRole("button", { name: /Knowledge.*Default/ });
  expect(kbButton).toBeInTheDocument();

  fireEvent.click(kbButton);
  expect(screen.getByText("Chemistry")).toBeInTheDocument();
});

it("names a selected library that the list leaves out without its owner's number", () => {
  const { container } = render(<Harness selectedKnowledgeBases={["account:u-2:kb:Notes", "algebra"]} />);
  screen.queryAllByRole("button", { expanded: false }).forEach((button) => fireEvent.click(button));
  expect(container.ownerDocument.body).toHaveTextContent("Notes");
  expect(container.ownerDocument.body).toHaveTextContent("algebra");
  expect(container.ownerDocument.body.innerHTML).not.toContain("account:u-2");
});
