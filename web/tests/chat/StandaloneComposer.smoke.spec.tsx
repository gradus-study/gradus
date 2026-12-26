// Modified by the Gradus project, 2026.
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import * as photoUpload from "@/core/composer/photos";

initI18n("en");

/**
 * Smoke coverage for the state pool `StandaloneComposer` owns behind the
 * stateless `ChatComposer`: the empty-input guard, the happy-path send
 * payload, and the streaming lock (with its ask_user escape hatch). The
 * composer shell itself is stood in by a stub that records the props, so
 * these tests pin the pool's decisions, not the presentation.
 */
const harness = vi.hoisted(() => ({
  submitted: vi.fn(),
  composerProps: null as Record<string, unknown> | null,
}));

vi.mock("@/components/chat/home/ChatComposer", () => ({
  default: (props: Record<string, unknown>) => {
    harness.composerProps = props;
    return null;
  },
}));

vi.mock("@/features/knowledge/api/catalog", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("@/features/knowledge/api/catalog")
  >()),
  listKnowledgeBases: vi.fn(async () => [{ name: "calculus" }]),
}));

vi.mock("@/lib/llm-options", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/llm-options")>()),
  listLLMOptions: vi.fn(async () => ({ options: [], active: null })),
}));

vi.mock("@/lib/subagents-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/subagents-api")>()),
  getSubagentSettings: vi.fn(async () => ({ consult_budget: 3 })),
}));

vi.mock("@/hooks/useAttachmentLimits", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/hooks/useAttachmentLimits")>()),
  useAttachmentLimits: () => ({
    maxFileBytes: 50 * 1024 * 1024,
  }),
}));

vi.mock("@/components/chat/HistorySessionPicker", () => ({
  default: () => null,
}));
vi.mock("@/components/chat/QuestionBankPicker", () => ({
  default: () => null,
}));
vi.mock("@/components/chat/PersonaPicker", () => ({ default: () => null }));
vi.mock("@/components/chat/BookReferencePicker", () => ({
  default: () => null,
}));
vi.mock("@/components/chat/home/CapabilityConfigCard", () => ({
  default: () => null,
}));
vi.mock("@/components/research/ResearchConfigPanel", () => ({
  default: () => null,
}));

const { default: StandaloneComposer } = await import(
  "@/components/chat/home/StandaloneComposer"
);

type ComposerSend = (content: string) => Promise<void> | void;

async function mount(
  overrides: {
    isStreaming?: boolean;
    awaitingUserReply?: boolean;
    mode?: "normal" | "learning";
  } = {},
): Promise<{ onSend: ComposerSend }> {
  await act(async () => {
    render(
      <StandaloneComposer
        onSubmit={harness.submitted}
        onCancelStreaming={() => undefined}
        isStreaming={overrides.isStreaming ?? false}
        awaitingUserReply={overrides.awaitingUserReply ?? false}
        hasMessages={false}
        inputPlaceholder="Ask"
        gradus={
          overrides.mode
            ? {
                mode: overrides.mode,
                webSearch: null,
                persona: { value: "" },
              }
            : undefined
        }
      />,
    );
  });
  return {
    onSend: harness.composerProps!.onSend as ComposerSend,
  };
}

const lastSubmission = () =>
  harness.submitted.mock.calls.at(-1)![0] as Record<string, unknown>;

// jsdom never loads pictures; behave like a browser without a decoder for them.
class UndecodableImage {
  onerror: (() => void) | null = null;
  set src(_url: string) {
    queueMicrotask(() => this.onerror?.());
  }
}

describe("StandaloneComposer smoke", () => {
  beforeEach(() => {
    vi.stubGlobal("Image", UndecodableImage);
    URL.createObjectURL ??= () => "blob:test";
    URL.revokeObjectURL ??= () => undefined;
  });
  afterEach(() => vi.unstubAllGlobals());

  beforeEach(() => {
    harness.submitted.mockClear();
    harness.composerProps = null;
  });

  it("forwards the panel's Compose tab to the underlying composer", async () => {
    const host = document.createElement("div");
    const openCompose = vi.fn();
    const closeCompose = vi.fn();
    const closePanel = vi.fn();

    await act(async () => {
      render(
        <StandaloneComposer
          onSubmit={harness.submitted}
          onCancelStreaming={() => undefined}
          isStreaming={false}
          hasMessages={false}
          inputPlaceholder="Ask"
          composeTab={{ open: true, owner: "main", active: true }}
          composeOwner="main"
          composeTabHost={host}
          onOpenComposeTab={openCompose}
          onCloseComposeTab={closeCompose}
          onCloseComposePanel={closePanel}
        />,
      );
    });

    expect(harness.composerProps?.composeTab).toEqual({
      open: true,
      owner: "main",
      active: true,
    });
    expect(harness.composerProps?.composeOwner).toBe("main");
    expect(harness.composerProps?.composeTabHost).toBe(host);
    expect(harness.composerProps?.onOpenComposeTab).toBe(openCompose);
    expect(harness.composerProps?.onCloseComposeTab).toBe(closeCompose);
    expect(harness.composerProps?.onCloseComposePanel).toBe(closePanel);
  });

  it("keeps the chosen files when the text answers the tutor's question", async () => {
    vi.spyOn(photoUpload, "preparePhoto").mockImplementation(async (file) => file);
    const { onSend } = await mount({ isStreaming: true, awaitingUserReply: true });
    await act(async () => {
      void (harness.composerProps!.onPaste as (event: unknown) => void)({
        clipboardData: {
          items: [{ kind: "file", getAsFile: () => new File(["x"], "a.pdf", { type: "application/pdf" }) }],
        },
        preventDefault: vi.fn(),
      });
    });
    await waitFor(() => expect(harness.composerProps!.attachments).toHaveLength(1));
    await act(async () => void (await onSend("because it is even")));
    expect(lastSubmission().content).toBe("because it is even");
    expect(harness.composerProps!.attachments).toMatchObject([{ filename: "a.pdf" }]);
  });

  it("applies the size limit to the redrawn photo and reports when it is ready", async () => {
    const huge = new File(["x"], "IMG_1.HEIC", { type: "image/heic" });
    Object.defineProperty(huge, "size", { value: 200 * 1024 * 1024 });
    const small = new File(["small"], "IMG_1.jpg", { type: "image/jpeg" });
    let finish!: (file: File) => void;
    const prepare = vi
      .spyOn(photoUpload, "preparePhoto")
      .mockReturnValue(new Promise((resolve) => (finish = resolve)));
    await mount();
    const preventDefault = vi.fn();

    await act(async () => {
      void (harness.composerProps!.onPaste as (event: unknown) => void)({
        clipboardData: { items: [{ kind: "file", getAsFile: () => huge }] },
        preventDefault,
      });
    });
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(prepare).toHaveBeenCalledWith(huge);
    expect(harness.composerProps!.preparingAttachments).toBe(true);

    await act(async () => finish(small));
    await waitFor(() =>
      expect(harness.composerProps!.preparingAttachments).toBe(false),
    );
    expect(harness.composerProps!.attachmentError).toBeNull();
    expect(harness.composerProps!.attachments).toEqual([
      expect.objectContaining({ type: "image", filename: "IMG_1.jpg" }),
    ]);
  });

  describe("while a photo is being redrawn", () => {
    const MB = 1024 * 1024;
    const sized = (name: string, type: string, megabytes: number) => {
      const file = new File(["x"], name, { type });
      Object.defineProperty(file, "size", { value: megabytes * MB });
      return file;
    };
    const paste = (...files: File[]) => {
      void (harness.composerProps!.onPaste as (event: unknown) => void)({
        clipboardData: {
          items: files.map((file) => ({ kind: "file", getAsFile: () => file })),
        },
        preventDefault: vi.fn(),
      });
    };
    const names = () =>
      (harness.composerProps!.attachments as { filename: string }[]).map(
        (item) => item.filename,
      );
    const photo = sized("photo.jpg", "image/jpeg", 40);
    let finish!: () => void;
    beforeEach(() => {
      vi.spyOn(photoUpload, "preparePhoto").mockImplementation((file) =>
        file.type === "image/jpeg"
          ? new Promise((resolve) => (finish = () => resolve(file)))
          : Promise.resolve(file),
      );
    });
    const documents = ["a", "b", "c", "d"].map((name) =>
      sized(`${name}.pdf`, "application/pdf", 45),
    );

    it("counts files that were added meanwhile", async () => {
      await mount();
      await act(async () => paste(photo));
      await act(async () => paste(...documents));
      await waitFor(() => expect(names()).toHaveLength(4));
      await act(async () => finish());
      await waitFor(() =>
        expect(harness.composerProps!.preparingAttachments).toBe(false),
      );
      expect(names()).toEqual(["a.pdf", "b.pdf", "c.pdf", "d.pdf"]);
      expect(harness.composerProps!.attachmentError).toMatch(/200 MB.*photo\.jpg/);
    });

    it("does not count files that were removed meanwhile", async () => {
      await mount();
      await act(async () => paste(...documents));
      await waitFor(() => expect(names()).toHaveLength(4));
      await act(async () => paste(photo));
      await act(async () =>
        (harness.composerProps!.onRemoveAttachment as (index: number) => void)(0),
      );
      await act(async () => finish());
      await waitFor(() =>
        expect(names()).toEqual(["b.pdf", "c.pdf", "d.pdf", "photo.jpg"]),
      );
      expect(harness.composerProps!.attachmentError).toBeNull();
    });

    it("counts files that were accepted but are still being read", async () => {
      await mount();
      // Both batches pass the check before either of them is listed.
      await act(async () => {
        paste(...documents);
        paste(...documents);
      });
      await waitFor(() =>
        expect(harness.composerProps!.preparingAttachments).toBe(false),
      );
      expect(names()).toHaveLength(4);
    });
  });

  it.each(["image/heic", ""])(
    "says so when nobody can open a HEIC photo of type %j",
    async (type) => {
      await mount();
      await act(async () => {
        void (harness.composerProps!.onPaste as (event: unknown) => void)({
          clipboardData: {
            items: [
              {
                kind: "file",
                getAsFile: () => new File(["x"], "IMG_1.HEIC", { type }),
              },
            ],
          },
          preventDefault: vi.fn(),
        });
      });
      await waitFor(() =>
        expect(harness.composerProps!.attachmentError).toBe(
          "This browser cannot open IMG_1.HEIC. Convert it to JPEG or take a screenshot, then add it again.",
        ),
      );
      expect(harness.composerProps!.attachments).toEqual([]);
    },
  );

  it("refuses to send while the input is empty", async () => {
    const { onSend } = await mount();

    await act(async () => {
      await onSend("");
    });
    await act(async () => {
      await onSend("   ");
    });

    expect(harness.submitted).not.toHaveBeenCalled();
  });

  it("sends the text and consumes one-shot state after the send", async () => {
    const { onSend } = await mount();
    expect(harness.composerProps?.knowledgeBases).toEqual([
      { name: "calculus" },
    ]);
    expect(harness.composerProps?.onToggleKB).toBeTypeOf("function");

    await act(async () => {
      await onSend("hello");
    });

    expect(harness.submitted).toHaveBeenCalledTimes(1);
    expect(lastSubmission()).toEqual(
      expect.objectContaining({
        content: "hello",
        attachments: [],
        knowledgeBases: [],
        historyReferences: [],
        questionNotebookReferences: [],
        persona: null,
        llmSelection: null,
        subagentBudget: null,
      }),
    );
    expect(lastSubmission().config).toMatchObject({
      _persistent_knowledge_bases: [],
    });

    await act(async () => {
      await onSend("");
    });
    expect(harness.submitted).toHaveBeenCalledTimes(1);
  });

  it("hides knowledge-base controls and sends no selection in learning mode", async () => {
    const { onSend } = await mount({ mode: "learning" });
    expect(harness.composerProps?.knowledgeBases).toEqual([]);
    expect(harness.composerProps?.selectedKnowledgeBases).toEqual([]);

    await act(async () => {
      await onSend("hello");
    });
    expect(lastSubmission()).toMatchObject({
      knowledgeBases: [],
      config: { _persistent_knowledge_bases: [] },
    });
  });

  it("locks the send while a turn is streaming", async () => {
    const { onSend } = await mount({ isStreaming: true });

    await act(async () => {
      await onSend("hello");
    });

    expect(harness.submitted).not.toHaveBeenCalled();
  });

  it("lets an ask_user answer through the streaming lock", async () => {
    const { onSend } = await mount({
      isStreaming: true,
      awaitingUserReply: true,
    });

    await act(async () => {
      await onSend("the answer");
    });

    expect(harness.submitted).toHaveBeenCalledTimes(1);
    expect(lastSubmission()).toEqual(
      expect.objectContaining({ content: "the answer" }),
    );
  });
});
