// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import * as photoUpload from "@/core/composer/photos";
import { invalidateClientCache } from "@/lib/client-cache";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";
import { replaceComposerText } from "../helpers/composer-editor";

initI18n("en");

vi.mock("next/dynamic", () => ({
  default: () => () => null,
}));

const { default: StandaloneComposer } = await import(
  "@/components/chat/home/StandaloneComposer"
);

const submitted = vi.fn();

async function mount(
  overrides: {
    isStreaming?: boolean;
    awaitingUserReply?: boolean;
    mode?: "normal" | "learning";
  } = {},
) {
  await act(async () => {
    render(
      <StandaloneComposer
        onSubmit={submitted}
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

  const send = async (content: string) => {
    const textbox = screen.getByRole("textbox");
    await act(async () => {
      replaceComposerText(textbox, content);
      fireEvent.keyDown(textbox, { key: "Enter" });
    });
  };

  return { send };
}

const lastSubmission = () =>
  submitted.mock.calls.at(-1)![0] as Record<string, unknown>;

const pasteFiles = (...files: File[]) => {
  const textbox = screen.getByRole("textbox");
  const event = new Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "clipboardData", {
    value: {
      items: files.map((file) => ({ kind: "file", getAsFile: () => file })),
    },
  });
  fireEvent(textbox, event);
  return event;
};

const attachmentNames = () =>
  screen
    .queryAllByRole("button", { name: /^Remove / })
    .map((button) => button.getAttribute("aria-label")!.replace(/^Remove /, ""));

// jsdom never loads pictures; behave like a browser without a decoder for them.
class UndecodableImage {
  onerror: (() => void) | null = null;
  set src(_url: string) {
    queueMicrotask(() => this.onerror?.());
  }
}

class StubUploadRequest {
  upload: { onprogress?: (event: { loaded: number }) => void } = {};
  onload?: () => void;
  onloadend?: () => void;
  status = 0;
  response: unknown = null;
  filename = "";
  open(_method: string, url: string) {
    const parsed = new URL(url, "http://localhost");
    this.filename = parsed.searchParams.get("filename") ?? "file";
  }
  setRequestHeader() {}
  send() {
    queueMicrotask(() => {
      this.status = 201;
      this.response = {
        upload_id: `u-${this.filename}`,
        filename: this.filename,
        mime_type: "application/octet-stream",
        size_bytes: 1,
        expires_at: Date.now() / 1000 + 3600,
      };
      this.onload?.();
      this.onloadend?.();
    });
  }
  abort() {}
}

describe("StandaloneComposer smoke", () => {
  beforeEach(() => {
    submitted.mockClear();
    invalidateClientCache("");
    vi.stubGlobal("Image", UndecodableImage);
    vi.stubGlobal("XMLHttpRequest", StubUploadRequest);
    URL.createObjectURL ??= () => "blob:test";
    URL.revokeObjectURL ??= () => undefined;

    stubFetch((request) => {
      if (request.pathname === "/api/knowledge-bases/list") {
        return jsonResponse([{ name: "calculus" }]);
      }
      if (request.pathname === "/api/settings/llm-options") {
        return jsonResponse({ options: [], active: null });
      }
      if (request.pathname === "/api/subagents/settings") {
        return jsonResponse({ consult_budget: 3, backends: {} });
      }
      if (request.pathname === "/api/settings/chat-attachments") {
        return jsonResponse({
          effective: { max_file_bytes: 50 * 1024 * 1024 },
        });
      }
      if (request.pathname === "/api/knowledge-bases/supported-file-types") {
        return jsonResponse({
          max_file_size_bytes: 50 * 1024 * 1024,
          extensions: [".pdf"],
          allow_any_extension: false,
        });
      }
      return undefined;
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("forwards the panel's Compose tab to the underlying composer", async () => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    const openCompose = vi.fn();
    const closeCompose = vi.fn();
    const closePanel = vi.fn();

    await act(async () => {
      render(
        <StandaloneComposer
          onSubmit={submitted}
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

    // When the Compose tab is open and active for this owner, the Compose tab body portals into the host.
    expect(host.querySelector('[data-compose-tab="true"]')).toBeInTheDocument();
    expect(within(host).getByRole("button", { name: "Send" })).toBeInTheDocument();
    host.remove();
  });

  it("keeps the chosen files when the text answers the tutor's question", async () => {
    vi.spyOn(photoUpload, "preparePhoto").mockImplementation(async (file) => file);
    const { send } = await mount({ isStreaming: true, awaitingUserReply: true });
    await act(async () => {
      pasteFiles(new File(["x"], "a.pdf", { type: "application/pdf" }));
    });
    await waitFor(() => expect(attachmentNames()).toEqual(["a.pdf"]));
    await send("because it is even");
    expect(lastSubmission().content).toBe("because it is even");
    expect(attachmentNames()).toEqual(["a.pdf"]);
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

    let pasteEvent!: Event;
    await act(async () => {
      pasteEvent = pasteFiles(huge);
    });
    expect(pasteEvent.defaultPrevented).toBe(true);
    expect(prepare).toHaveBeenCalledWith(huge);
    expect(document.querySelector('[data-keep-page="true"]')).toBeInTheDocument();
    expect(attachmentNames()).toEqual([]);

    await act(async () => finish(small));
    await waitFor(() => expect(attachmentNames()).toEqual(["IMG_1.jpg"]));
    expect(screen.queryByText(/exceeds|too large|cannot open/i)).toBeNull();
  });

  describe("while a photo is being redrawn", () => {
    const MB = 1024 * 1024;
    const sized = (name: string, type: string, megabytes: number) => {
      const file = new File(["x"], name, { type });
      Object.defineProperty(file, "size", { value: megabytes * MB });
      return file;
    };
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
      await act(async () => { pasteFiles(photo); });
      await act(async () => { pasteFiles(...documents); });
      await waitFor(() => expect(attachmentNames()).toHaveLength(4));
      await act(async () => finish());
      await waitFor(() => expect(screen.queryByText(/Preparing/)).toBeNull());
      expect(attachmentNames()).toEqual(["a.pdf", "b.pdf", "c.pdf", "d.pdf"]);
      expect(screen.getByText(/200 MB.*photo\.jpg/)).toBeInTheDocument();
    });

    it("does not count files that were removed meanwhile", async () => {
      await mount();
      await act(async () => { pasteFiles(...documents); });
      await waitFor(() => expect(attachmentNames()).toHaveLength(4));
      await act(async () => { pasteFiles(photo); });
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Remove a.pdf" }));
      });
      await act(async () => finish());
      await waitFor(() =>
        expect(attachmentNames()).toEqual(["b.pdf", "c.pdf", "d.pdf", "photo.jpg"]),
      );
      expect(screen.queryByText(/200 MB/)).toBeNull();
    });

    it("counts files that were accepted but are still being read", async () => {
      await mount();
      // Both batches pass the check before either of them is listed.
      await act(async () => {
        pasteFiles(...documents);
        pasteFiles(...documents);
      });
      await waitFor(() => expect(attachmentNames()).toHaveLength(4));
      expect(screen.queryByText(/Preparing/)).toBeNull();
    });
  });

  it.each(["image/heic", ""])(
    "says so when nobody can open a HEIC photo of type %j",
    async (type) => {
      await mount();
      await act(async () => {
        pasteFiles(new File(["x"], "IMG_1.HEIC", { type }));
      });
      expect(
        await screen.findByText(
          "This browser cannot open IMG_1.HEIC. Convert it to JPEG or take a screenshot, then add it again.",
        ),
      ).toBeInTheDocument();
      expect(attachmentNames()).toEqual([]);
    },
  );

  it("refuses to send while the input is empty", async () => {
    const { send } = await mount();

    await send("");
    await send("   ");

    expect(submitted).not.toHaveBeenCalled();
  });

  it("sends the text and consumes one-shot state after the send", async () => {
    const { send } = await mount({ mode: "normal" });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /Knowledge bases/ }));
    expect(
      screen.getByRole("menuitemcheckbox", { name: "calculus" }),
    ).toBeInTheDocument();

    await send("hello");

    expect(submitted).toHaveBeenCalledTimes(1);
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

    await send("");
    expect(submitted).toHaveBeenCalledTimes(1);
  });

  it("hides knowledge-base controls and sends no selection in learning mode", async () => {
    const { send } = await mount({ mode: "learning" });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(screen.queryByRole("menuitem", { name: /Knowledge bases/ })).toBeNull();

    await send("hello");
    expect(lastSubmission()).toMatchObject({
      knowledgeBases: [],
      config: { _persistent_knowledge_bases: [] },
    });
  });

  it("locks the send while a turn is streaming", async () => {
    const { send } = await mount({ isStreaming: true });

    await send("hello");

    expect(submitted).not.toHaveBeenCalled();
  });

  it("lets an ask_user answer through the streaming lock", async () => {
    const { send } = await mount({
      isStreaming: true,
      awaitingUserReply: true,
    });

    await send("the answer");

    expect(submitted).toHaveBeenCalledTimes(1);
    expect(lastSubmission()).toEqual(
      expect.objectContaining({ content: "the answer" }),
    );
  });
});
