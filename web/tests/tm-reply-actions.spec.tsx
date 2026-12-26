// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Gradus message actions: reply exports and the hover action row.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatMessageList } from "@/features/chat/messages";
import { ReplyActions } from "@/features/ui-layout/tm/chat/ReplyActions";
import {
  replyMarkdown,
  replyTitle,
  type ReplyTurn,
} from "@/features/ui-layout/tm/chat/message-export";
import {
  PrintedPage,
  ReplyPdfExporter,
  ReplyStage,
} from "@/features/ui-layout/tm/chat/reply-pdf";
import { initI18n } from "@/i18n/init";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

// Mermaid measures a live layout; a stub keeps the document test about the
// document, and can draw late (or never) the way a real chart sometimes does.
// The syntax highlighter is heavy and has its own tests.
const diagram = vi.hoisted(() => ({ delayMs: 0, stuck: false }));
vi.mock("@/components/Mermaid", () => ({
  default: ({ chart }: { chart: string }) => <StubMermaid chart={chart} />,
}));
vi.mock("@/components/common/RichCodeBlock", () => ({
  default: ({ raw }: { raw: string }) => (
    <pre className="md-code-block">
      <code>{raw}</code>
    </pre>
  ),
}));

initI18n("en");

const turn: ReplyTurn = {
  question: "How does damping change overshoot?\nAsk with an example.",
  answer: "Less damping, more overshoot.",
  sessionId: "s1",
  messageId: 7,
};

describe("a reply taken out of the conversation", () => {
  it("is named by the first line of its question", () => {
    expect(replyTitle(turn, "Chat reply")).toBe("How does damping change overshoot?");
    expect(replyTitle({ ...turn, question: "  " }, "Chat reply")).toBe("Chat reply");
    expect(replyTitle({ ...turn, question: "x".repeat(200) }, "")).toHaveLength(80);
  });

  it("exports as Markdown with its question and answer, or the answer alone", () => {
    const at = new Date("2026-11-16T00:00:00Z");
    const both = replyMarkdown(turn, "T", at);
    expect(both).toContain("## User\n\nHow does damping change overshoot?");
    expect(both).toContain("## Assistant\n\nLess damping, more overshoot.");
    expect(replyMarkdown({ ...turn, question: "" }, "T", at)).not.toContain("## User");
  });
});

describe("export", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("downloads the question and reply as Markdown", async () => {
    const user = userEvent.setup();
    let capturedBlob: Blob | null = null;
    let capturedDownload = "";
    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockImplementation((obj: Blob | MediaSource) => {
      capturedBlob = obj as Blob;
      return "blob:markdown-export";
    });
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      capturedDownload = this.download;
    });

    render(<ReplyActions turn={turn} />);
    await user.click(screen.getByRole("button", { name: "Export" }));
    const menu = screen.getByRole("menu", { name: "Export" });
    expect(within(menu).getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Markdown", "PDF"]);
    await user.click(within(menu).getByRole("menuitem", { name: "Markdown" }));

    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:markdown-export");
    expect(capturedDownload).toMatch(/^How-does-damping-change-overshoot-\d{4}-\d{2}-\d{2}\.md$/);
    const markdown = await capturedBlob!.text();
    expect(markdown).toContain("# How does damping change overshoot?");
    expect(markdown).toContain(`## User\n\n${turn.question}`);
    expect(markdown).toContain(`## Assistant\n\n${turn.answer}`);
    expect(screen.queryByRole("menu", { name: "Export" })).toBeNull();
  });
});

describe("export as PDF", () => {
  /** Math, a table, a highlighted code block and a diagram: the whole pipeline. */
  const pdfTurn: ReplyTurn = {
    question: "How does damping change overshoot?\nAsk with an example.",
    answer: [
      "Overshoot falls as damping rises.",
      "",
      "$$\\zeta = \\frac{c}{2\\sqrt{km}}$$",
      "",
      "| Damping | Overshoot |",
      "| --- | --- |",
      "| 0.2 | 52% |",
      "",
      "```ts",
      "const overshoot = (zeta: number) => Math.exp(-Math.PI * zeta);",
      "```",
      "",
      "```mermaid",
      "graph TD; A-->B;",
      "```",
    ].join("\n"),
  };

  beforeEach(() => {
    diagram.delayMs = 0;
    diagram.stuck = false;
    // The print frame lives outside React, so a test that never closes its
    // dialog would otherwise leave it for the next one.
    document.querySelectorAll("iframe").forEach((frame) => frame.remove());
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  /**
   * jsdom gives an iframe its own Window, so the dialog is intercepted at the
   * exporter's single print call rather than on the parent's window.print. The
   * document is captured at that moment: what it holds then is what prints.
   */
  const watchDialog = () => {
    const printed: Document[] = [];
    const dialog = vi
      .spyOn(ReplyPdfExporter.prototype as unknown as { openPrintDialog(win: Window): void }, "openPrintDialog")
      .mockImplementation((win: Window) => {
        printed.push(win.document);
      });
    vi.spyOn(window, "print").mockImplementation(() => undefined);
    return { dialog, printed };
  };

  const askForPdf = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(screen.getByRole("button", { name: "Export" }));
    await user.click(screen.getByRole("menuitem", { name: "PDF" }));
  };

  it("prints one document made from the reply's Markdown, then drops the frame", async () => {
    const user = userEvent.setup();
    const { dialog, printed } = watchDialog();

    render(<ReplyActions turn={pdfTurn} />);
    await askForPdf(user);

    await waitFor(() => expect(dialog).toHaveBeenCalledTimes(1), { timeout: 5000 });
    const frame = document.querySelector("iframe");
    expect(frame).not.toBeNull();
    const doc = printed[0];

    // Measured at the printed column, not at a full A4 sheet.
    expect(frame!.style.width).toBe("658px");
    expect(window.print).not.toHaveBeenCalled();
    expect(doc.title).toBe("How does damping change overshoot?");
    expect(doc.querySelector(".tm-print-header h1")?.textContent).toBe("How does damping change overshoot?");
    expect(doc.querySelector(".tm-print-date")?.textContent).not.toBe("");
    expect(doc.querySelector(".tm-print-question .tm-print-label")?.textContent).toBe("Question");
    expect(doc.querySelector(".tm-print-ask")?.textContent).toContain("Ask with an example.");

    // The body is the shared pipeline's output, not the chat DOM.
    expect(doc.querySelector(".tm-print-body .katex")).not.toBeNull();
    expect(doc.querySelector(".tm-print-body table th")?.textContent).toBe("Damping");
    expect(doc.querySelector(".tm-print-body pre code")?.textContent).toContain("const overshoot");
    expect(doc.querySelector('.tm-print-body [data-md-figure="mermaid"] svg')).not.toBeNull();
    // The on-screen reply keeps its heading ids; the copy must not duplicate
    // them. Ids inside an SVG are the diagram's own and stay.
    for (const element of Array.from(doc.querySelectorAll(".tm-print-body [id]"))) {
      expect(element.closest("svg")).not.toBeNull();
    }

    // No chat chrome, and no chat message wrapper, comes along.
    expect(doc.querySelector(".tm-print-body button, .tm-print-body .dt-msg-actions")).toBeNull();
    expect(doc.querySelector("[data-chat-message-role], [data-chat-message-id]")).toBeNull();

    // Paper rules travel with the document: A4 paging and a page counter.
    const css = [...doc.querySelectorAll("style")].map((style) => style.textContent).join("\n");
    expect(css).toContain("size: A4");
    expect(css).toContain('content: counter(page) " / " counter(pages)');

    frame!.contentWindow!.dispatchEvent(new Event("afterprint"));
    await waitFor(() => expect(document.querySelector("iframe")).toBeNull());
  });

  it("keeps the diagram's id, its scoped style and its marker references", async () => {
    const user = userEvent.setup();
    const { dialog, printed } = watchDialog();

    render(<ReplyActions turn={pdfTurn} />);
    await askForPdf(user);
    await waitFor(() => expect(dialog).toHaveBeenCalledTimes(1), { timeout: 5000 });
    const doc = printed[0];

    // Mermaid scopes its stylesheet by the svg's own id; stripping that id
    // printed every node as a solid black box.
    const svg = doc.querySelector<SVGSVGElement>('[data-md-figure="mermaid"] svg[id]');
    expect(svg).not.toBeNull();
    const id = svg!.id;
    expect(id).toMatch(/^mermaid-/);
    expect(svg!.querySelector("style")?.textContent).toContain(`#${id} .node rect`);
    // Markers and gradients are referenced by url(#…) — the defs must keep
    // the ids those references name.
    const edge = svg!.querySelector<SVGPathElement>("[marker-end]");
    const markerId = /url\(#([^)]+)\)/.exec(edge!.getAttribute("marker-end") ?? "")?.[1];
    expect(markerId).toBeTruthy();
    expect(doc.getElementById(markerId!)).not.toBeNull();
    expect(svg!.querySelector("defs linearGradient[id]")).not.toBeNull();
  });

  it("prints the radical sign of a stretchy square root as a visible SVG", async () => {
    const user = userEvent.setup();
    const { dialog, printed } = watchDialog();

    render(
      <ReplyActions
        turn={{ question: "Overshoot?", answer: "$$M_p = e^{-\\zeta\\pi/\\sqrt{1-\\zeta^2}}$$" }}
      />,
    );
    await askForPdf(user);
    await waitFor(() => expect(dialog).toHaveBeenCalledTimes(1), { timeout: 5000 });
    const doc = printed[0];

    // KaTeX draws a small radical with a 400em-wide stretchy SVG; the path
    // must survive the clone, and no template rule may clamp its geometry.
    const radical = doc.querySelector(".katex .hide-tail svg");
    expect(radical).not.toBeNull();
    expect(radical!.getAttribute("width")).toBe("400em");
    expect(radical!.querySelector("path")?.getAttribute("d")).toContain("M95");
    const css = [...doc.querySelectorAll("style")].map((style) => style.textContent).join("\n");
    // katex.css itself is a CSS import jsdom does not load; in the browser it
    // supplies `.katex svg { position:absolute; height:inherit; … }`. What the
    // template must not do is override that geometry for every svg.
    expect(css).toContain(".tm-print-body [data-md-figure] svg");
    expect(css).not.toMatch(/\.tm-print-body svg\s*\{/);
  });

  it("keeps a hostile title and question as text", async () => {
    const user = userEvent.setup();
    const { dialog, printed } = watchDialog();
    const hostile = '<img src=x onerror="window.__pwned = 1"><script>window.__pwned = 2</script>';

    render(<ReplyActions turn={{ question: hostile, answer: "A plain answer." }} />);
    await askForPdf(user);
    await waitFor(() => expect(dialog).toHaveBeenCalledTimes(1), { timeout: 5000 });

    const doc = printed[0];
    expect(doc.querySelector(".tm-print-header h1")?.textContent).toBe(hostile);
    expect(doc.querySelector(".tm-print-ask")?.textContent).toBe(hostile);
    expect(doc.querySelectorAll("img, script")).toHaveLength(0);
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
  });

  it("waits for a diagram that draws late, and for the formula beside it", async () => {
    const user = userEvent.setup();
    const { dialog, printed } = watchDialog();
    diagram.delayMs = 250;

    render(
      <ReplyActions
        turn={{ question: "Root two?", answer: "$$\\sqrt{2}$$\n\n```mermaid\ngraph TD; A-->B;\n```" }}
      />,
    );
    await askForPdf(user);
    expect(dialog).not.toHaveBeenCalled();

    // The stage is laid out but unreachable: no screen reader, no find-in-page.
    const stage = document.querySelector("[data-diagram-palette]");
    expect(stage).toHaveAttribute("aria-hidden", "true");
    expect(stage).toHaveAttribute("inert");

    await waitFor(() => expect(dialog).toHaveBeenCalledTimes(1), { timeout: 5000 });
    const doc = printed[0];
    expect(doc.querySelector(".tm-print-body .katex")).not.toBeNull();
    expect(doc.querySelector('[data-md-figure="mermaid"] [data-mermaid-state="ready"] svg')).not.toBeNull();
  });

  it("opens one dialog for one reply, however often PDF is clicked", async () => {
    const user = userEvent.setup();
    const { dialog } = watchDialog();
    diagram.delayMs = 400;

    render(<ReplyActions turn={pdfTurn} />);
    await askForPdf(user);
    await askForPdf(user);

    await waitFor(() => expect(dialog).toHaveBeenCalledTimes(1), { timeout: 5000 });
    expect(document.querySelectorAll("iframe")).toHaveLength(1);
    await new Promise((resolve) => setTimeout(resolve, 500));
    expect(dialog).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll("iframe")).toHaveLength(1);
  });

  it("opens no dialog when the reply goes away mid-export", async () => {
    const user = userEvent.setup();
    const { dialog } = watchDialog();
    diagram.delayMs = 400;

    const view = render(<ReplyActions turn={pdfTurn} />);
    await askForPdf(user);
    view.unmount();

    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(dialog).not.toHaveBeenCalled();
    expect(document.querySelector("iframe")).toBeNull();
  });

  it(
    "still prints when a diagram never draws",
    async () => {
      const user = userEvent.setup();
      const { dialog, printed } = watchDialog();
      diagram.stuck = true;

      render(<ReplyActions turn={pdfTurn} />);
      await askForPdf(user);
      expect(ReplyStage.timeoutMs).toBe(5000);

      await waitFor(() => expect(dialog).toHaveBeenCalledTimes(1), { timeout: 9000 });
      // The cap let go of the wait; the unfinished chart is simply not there.
      expect(printed[0].querySelector('[data-mermaid-state="loading"]')).not.toBeNull();
      expect(printed[0].querySelector(".tm-print-body .katex")).not.toBeNull();
    },
    15000,
  );

  it("prints a code panel painted for a dark theme as plain text on paper", () => {
    const doc = document.implementation.createHTMLDocument("reply");
    const body = doc.createElement("div");
    body.className = "tm-print-body";
    body.innerHTML =
      '<div class="md-code-block" style="background-color: rgb(31, 41, 55); color: rgb(229, 231, 235)">' +
      '<pre><code style="color: rgb(171, 178, 191)">const x = 1;</code></pre></div>' +
      '<div class="md-code-block" style="background-color: rgb(250, 250, 250); color: rgb(56, 58, 66)">' +
      '<pre><code style="color: rgb(160, 32, 240)">const y = 2;</code></pre></div>';
    doc.body.appendChild(body);

    new PrintedPage(doc).tidy();

    const [dark, light] = body.querySelectorAll<HTMLElement>(".md-code-block");
    expect(dark.style.backgroundColor).toBe("");
    expect(dark.querySelector("code")?.style.color).toBe("");
    // A light theme's highlighting already reads on paper, so it stays.
    expect(light.style.backgroundColor).toBe("rgb(250, 250, 250)");
    expect(light.querySelector("code")?.style.color).toBe("rgb(160, 32, 240)");
  });

  it("reads readiness off the rendered results, not off the Markdown source", async () => {
    const root = document.createElement("div");
    root.innerHTML =
      '<div class="md-renderer" data-md-math="ready">' +
      // KaTeX's own SVG is a formula, never a diagram.
      '<span class="katex"><svg></svg></span><span class="katex-error">\\sqrt</span>' +
      // A chart that failed is a result: its error card ends the wait.
      '<div data-md-figure="mermaid"><div data-mermaid-state="error"><pre>bad chart</pre></div></div>' +
      '<div data-md-figure="code"><div class="md-code-block"><pre><code>x</code></pre></div></div>' +
      "</div>";
    const stage = new ReplyStage(root, { quietMs: 20, timeoutMs: 400 });

    const started = Date.now();
    await stage.settled();

    expect(Date.now() - started).toBeLessThan(400);
    expect(stage.mathCount()).toBe(2);
  });

  it("strips heading ids from the copy but never ids inside an SVG", () => {
    const root = document.createElement("div");
    root.innerHTML =
      '<h2 id="citation-1">Sources</h2>' +
      '<div data-md-figure="mermaid"><svg id="mermaid-9">' +
      "<style>#mermaid-9 .node rect{fill:#fff}</style>" +
      '<defs><marker id="mermaid-9_pointEnd"><path d="M0,0 L10,5"/></marker></defs>' +
      '<g class="node"><rect/><path marker-end="url(#mermaid-9_pointEnd)"/></g>' +
      "</svg></div>";
    const stage = new ReplyStage(root);

    const copy = document.createElement("div");
    copy.innerHTML = stage.markup();

    expect(copy.querySelector("h2")?.hasAttribute("id")).toBe(false);
    expect(copy.querySelector("svg")?.id).toBe("mermaid-9");
    expect(copy.querySelector("style")?.textContent).toContain("#mermaid-9 .node rect");
    expect(copy.querySelector("marker")?.id).toBe("mermaid-9_pointEnd");
    expect(copy.querySelector("[marker-end]")?.getAttribute("marker-end")).toBe("url(#mermaid-9_pointEnd)");
  });

  it("keeps waiting while a figure is still drawing, up to its cap", async () => {
    const root = document.createElement("div");
    root.innerHTML =
      '<div data-md-figure="mermaid"><div data-mermaid-state="loading">Rendering diagram...</div></div>';
    const stage = new ReplyStage(root, { quietMs: 20, timeoutMs: 120 });

    const started = Date.now();
    await stage.settled();

    expect(Date.now() - started).toBeGreaterThanOrEqual(100);
  });
});

/** Mermaid's three states, on the same markers the real component publishes. */
function StubMermaid({ chart }: { chart: string }) {
  const [ready, setReady] = useState(!diagram.stuck && diagram.delayMs === 0);
  useEffect(() => {
    if (diagram.stuck || diagram.delayMs === 0) return;
    const timer = setTimeout(() => setReady(true), diagram.delayMs);
    return () => clearTimeout(timer);
  }, [chart]);
  if (!ready) return <div data-mermaid-state="loading">Rendering diagram...</div>;
  return (
    <div data-mermaid-state="ready">
      <MermaidShape chart={chart} />
    </div>
  );
}

/**
 * The parts of a real mermaid drawing that reference each other by id: the
 * root's id scopes its <style>, and edges point at markers/defs by url(#…).
 * (Real mermaid needs a live layout — getBBox — which jsdom does not have.)
 */
let stubChartSerial = 0;
function MermaidShape({ chart }: { chart: string }) {
  const [id] = useState(() => `mermaid-${++stubChartSerial}`);
  return (
    <svg id={id} data-testid="mermaid" aria-label={chart} xmlns="http://www.w3.org/2000/svg">
      <style>{`#${id}{font-size:16px}#${id} .node rect{fill:#faf9f7;stroke:#57534e}`}</style>
      <defs>
        <marker id={`${id}_flowchart-v2-pointEnd`} orient="auto">
          <path d="M0,0 L10,5 L0,10" />
        </marker>
        <linearGradient id={`${id}-gradient`}>
          <stop offset="0%" stopColor="#faf9f7" />
        </linearGradient>
      </defs>
      <g className="node">
        <rect width="40" height="24" />
      </g>
      <path className="edge" marker-end={`url(#${id}_flowchart-v2-pointEnd)`} d="M40,12 L80,12" />
    </svg>
  );
}

describe("the Gradus reply row", () => {
  beforeEach(() => {
    stubFetch(() => jsonResponse({ ui: { voice_autoplay: false } }));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const messages = [
    { id: 1, role: "user" as const, content: "Question one", parentMessageId: null },
    { id: 2, role: "assistant" as const, content: "Answer one", parentMessageId: 1 },
  ];

  it("orders copy, regenerate, the surface's own, then read-aloud and delete, and hands the surface the question", () => {
    const extra = vi.fn(() => <button type="button">Extra</button>);
    const { container } = render(
      <ChatMessageList
        messages={messages}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
        onDeleteTurn={() => undefined}
        revealActions
        assistantActions={extra}
      />,
    );
    const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
    expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(reply.getByRole("button", { name: "Regenerate" })).toBeInTheDocument();
    const row = reply.getByRole("button", { name: "Extra" }).closest(".dt-msg-actions") as HTMLElement;
    expect(row).not.toBeNull();
    const names = within(row).getAllByRole("button").map((button) => button.getAttribute("aria-label") ?? button.textContent);
    expect(names.slice(0, 3)).toEqual(["Copy", "Regenerate", "Extra"]);
    expect(names[3]).toBe("Play aloud");
    expect(names[4]).toMatch(/Delete/);
    expect(extra).toHaveBeenCalledWith(
      expect.objectContaining({ id: 2 }),
      expect.objectContaining({ id: 1, content: "Question one" }),
    );
  });

  it("is unchanged elsewhere", () => {
    const { container } = render(
      <ChatMessageList
        messages={messages}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );
    const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
    expect(reply.getByRole("button", { name: "Play aloud" })).toBeInTheDocument();
    expect(container.querySelector(".dt-msg-actions")).toBeNull();
  });

  describe("copy feedback and tooltip lifecycle", () => {
    afterEach(() => {
      vi.useRealTimers();
      vi.restoreAllMocks();
    });

    const setVisibility = (state: "hidden" | "visible") => {
      Object.defineProperty(document, "visibilityState", {
        configurable: true,
        value: state,
      });
      Object.defineProperty(document, "hidden", {
        configurable: true,
        value: state === "hidden",
      });
      fireEvent(document, new Event("visibilitychange"));
    };

    it("resets copied state and hides any tooltip when the page becomes hidden and visible again", async () => {
      const user = userEvent.setup();
      const copy = vi.fn(async () => undefined);
      const { container } = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
      const copyBtn = reply.getByRole("button", { name: "Copy" });

      await user.click(copyBtn);
      expect(copy).toHaveBeenCalledWith("Answer one");
      await waitFor(() =>
        expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument(),
      );
      // Pointer click must not leave focus stranded on the button.
      expect(copyBtn).not.toHaveFocus();
      expect(document.body.querySelector('[role="tooltip"].fixed')).toBeNull();

      act(() => {
        setVisibility("hidden");
        setVisibility("visible");
      });

      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Copied" })).toBeNull();
      expect(document.body.querySelector('[role="tooltip"].fixed')).toBeNull();
    });

    it("resets copied state when the window blurs and when the timer expires", async () => {
      vi.useFakeTimers();
      const copy = vi.fn(async () => undefined);
      const { container } = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);

      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copy" }));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();

      act(() => {
        vi.advanceTimersByTime(1600);
      });
      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Copied" })).toBeNull();

      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copy" }));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();

      act(() => {
        fireEvent(window, new Event("blur"));
      });
      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Copied" })).toBeNull();
    });

    it("starts idle on remount after unmounting while copied", async () => {
      const user = userEvent.setup();
      const copy = vi.fn(async () => undefined);
      const first = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const firstReply = within(first.container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
      await user.click(firstReply.getByRole("button", { name: "Copy" }));
      await waitFor(() =>
        expect(firstReply.getByRole("button", { name: "Copied" })).toBeInTheDocument(),
      );
      first.unmount();

      const second = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const secondReply = within(second.container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
      expect(secondReply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(secondReply.queryByRole("button", { name: "Copied" })).toBeNull();
    });

    it("clears previous feedback when a new copy starts and ignores out-of-order completions", async () => {
      vi.useFakeTimers();
      const deferred = () => {
        let resolve!: () => void;
        let reject!: (err: unknown) => void;
        const promise = new Promise<void>((res, rej) => {
          resolve = res;
          reject = rej;
        });
        return { promise, resolve, reject };
      };

      const first = deferred();
      const second = deferred();
      const third = deferred();
      const copy = vi
        .fn()
        .mockReturnValueOnce(first.promise)
        .mockReturnValueOnce(second.promise)
        .mockReturnValueOnce(third.promise);

      const { container } = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);

      // 1. First copy succeeds -> shows "Copied".
      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copy" }));
        first.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();

      // 2. Second copy starts before the 1600ms timer expires and stays pending:
      //    previous "Copied" feedback must clear immediately.
      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copied" }));
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Copied" })).toBeNull();

      // 3. Third copy starts while second is still pending, and completes first.
      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copy" }));
        third.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();

      // 4. Stale second copy rejects out of order -> must not overwrite "Copied".
      await act(async () => {
        second.reject(new Error("stale failure"));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Could not copy" })).toBeNull();

      // 5. Latest copy's 1600ms timer resets back to "Copy".
      act(() => {
        vi.advanceTimersByTime(1600);
      });
      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    });
  });

  it("shows Regenerate on the last tm_mastery reply, hides it on earlier or streaming replies, and wires Regenerate/Retry clicks", async () => {
    const user = userEvent.setup();
    const onRegenerateMessage = vi.fn();
    const onRetryTurn = vi.fn();
    const tmMessages = [
      { id: 1, role: "user" as const, content: "Q1", capability: "tm_mastery", parentMessageId: null },
      { id: 2, role: "assistant" as const, content: "A1", parentMessageId: 1 },
      { id: 3, role: "user" as const, content: "Q2", capability: "tm_mastery", parentMessageId: 2 },
      { id: 4, role: "assistant" as const, content: "A2", parentMessageId: 3 },
    ];
    const { container, rerender, unmount } = render(
      <ChatMessageList
        messages={tmMessages}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={onRegenerateMessage}
        revealActions
      />,
    );
    const firstReply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
    const lastReply = within(container.querySelector('[data-chat-message-id="4"]') as HTMLElement);
    expect(firstReply.queryByRole("button", { name: "Regenerate" })).toBeNull();
    await user.click(lastReply.getByRole("button", { name: "Regenerate" }));
    expect(onRegenerateMessage).toHaveBeenCalledTimes(1);

    await act(async () => {
      rerender(
        <ChatMessageList
          messages={tmMessages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={onRegenerateMessage}
          onRetryTurn={onRetryTurn}
          revealActions
        />,
      );
      await Promise.resolve();
    });
    const retryReply = within(container.querySelector('[data-chat-message-id="4"]') as HTMLElement);
    expect(retryReply.queryByRole("button", { name: "Regenerate" })).toBeNull();
    await user.click(retryReply.getByRole("button", { name: "Retry" }));
    expect(onRetryTurn).toHaveBeenCalledWith(expect.objectContaining({ id: 3, capability: "tm_mastery" }));

    await act(async () => {
      rerender(
        <ChatMessageList
          messages={tmMessages}
          isStreaming
          sessionId="s1"
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={onRegenerateMessage}
          revealActions
        />,
      );
      await Promise.resolve();
    });
    const streamingLastReply = within(container.querySelector('[data-chat-message-id="4"]') as HTMLElement);
    expect(streamingLastReply.queryByRole("button", { name: "Regenerate" })).toBeNull();
    unmount();
  });

  it("allows chat Regenerate and Retry clicks on the last reply", async () => {
    const user = userEvent.setup();
    const onRegenerateMessage = vi.fn();
    const onRetryTurn = vi.fn();
    const solveMessages = [
      { id: 10, role: "user" as const, content: "Solve x^2 = 4", capability: "chat", parentMessageId: null },
      { id: 11, role: "assistant" as const, content: "x = 2 or x = -2", parentMessageId: 10 },
    ];
    const { container, rerender, unmount } = render(
      <ChatMessageList
        messages={solveMessages}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={onRegenerateMessage}
        revealActions
      />,
    );
    const reply = within(container.querySelector('[data-chat-message-id="11"]') as HTMLElement);
    await user.click(reply.getByRole("button", { name: "Regenerate" }));
    expect(onRegenerateMessage).toHaveBeenCalledTimes(1);

    await act(async () => {
      rerender(
        <ChatMessageList
          messages={solveMessages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={onRegenerateMessage}
          onRetryTurn={onRetryTurn}
          revealActions
        />,
      );
      await Promise.resolve();
    });
    await user.click(reply.getByRole("button", { name: "Retry" }));
    expect(onRetryTurn).toHaveBeenCalledWith(expect.objectContaining({ id: 10, capability: "chat" }));
    unmount();
  });
});
