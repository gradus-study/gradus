// MIT-licensed project file (not derived from DeepTutor sources).
// PDF document fidelity, rendering readiness and print-dialog lifecycle.
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import RichMarkdownRenderer from "@/components/common/RichMarkdownRenderer";
import { ReplyActions } from "@/features/ui-layout/tm/chat/ReplyActions";
import type { ReplyTurn } from "@/features/ui-layout/tm/chat/message-export";
import { PrintedPage, ReplyStage } from "@/features/ui-layout/tm/chat/reply-pdf";
import { initI18n } from "@/i18n/init";
import { AppShellTestProvider } from "@/tests/helpers/boundary";
import { diagram } from "@/tests/helpers/tm-reply-support";

vi.mock("mermaid", async () => (await import("@/tests/helpers/tm-reply-support")).mermaidLibrary);

initI18n("en");

// Replies are always shown inside the app shell, whose code-block theme the highlighter reads.
const renderInShell = (ui: React.ReactElement) => render(ui, { wrapper: AppShellTestProvider });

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
    vi.useRealTimers();
  });

  /**
   * jsdom gives an iframe its own Window, so the dialog is caught on the print
   * frame's window as the frame is added. The document is captured at the
   * moment of printing: what it holds then is what prints.
   */
  const watchDialog = () => {
    const printed: Document[] = [];
    const dialog = vi.fn((win: Window) => {
      printed.push(win.document);
    });
    const watcher = new MutationObserver((changes) => {
      for (const change of changes) {
        change.addedNodes.forEach((node) => {
          const win = node instanceof HTMLIFrameElement ? node.contentWindow : null;
          if (win) win.print = () => dialog(win);
        });
      }
    });
    watcher.observe(document.body, { childList: true });
    onTestFinished(() => watcher.disconnect());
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

    renderInShell(<ReplyActions turn={pdfTurn} />);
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

    renderInShell(<ReplyActions turn={pdfTurn} />);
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

    renderInShell(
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

    renderInShell(<ReplyActions turn={{ question: hostile, answer: "A plain answer." }} />);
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

    renderInShell(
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

    renderInShell(<ReplyActions turn={pdfTurn} />);
    await askForPdf(user);
    await askForPdf(user);
    await waitFor(() => expect(dialog).toHaveBeenCalledTimes(1), { timeout: 5000 });
    await waitFor(() => expect(document.querySelectorAll("iframe")).toHaveLength(1));
    expect(document.querySelectorAll("iframe")).toHaveLength(1);
    expect(dialog).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll("iframe")).toHaveLength(1);
  });

  it("opens no dialog when the reply goes away mid-export", async () => {
    const user = userEvent.setup();
    const { dialog } = watchDialog();
    diagram.delayMs = 400;

    const view = renderInShell(<ReplyActions turn={pdfTurn} />);
    await askForPdf(user);
    vi.useFakeTimers();
    view.unmount();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(diagram.delayMs + ReplyStage.quietMs);
    });
    expect(dialog).not.toHaveBeenCalled();
    expect(document.querySelector("iframe")).toBeNull();
  });

  it(
    "still prints when a diagram never draws",
    async () => {
      const user = userEvent.setup();
      const { dialog, printed } = watchDialog();
      diagram.stuck = true;

      renderInShell(<ReplyActions turn={pdfTurn} />);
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
    vi.useFakeTimers();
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

    let finished = false;
    const settled = stage.settled().then(() => {
      finished = true;
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ReplyStage.quietMs);
    });
    await settled;
    expect(finished).toBe(true);
    expect(stage.mathCount()).toBe(2);
    vi.useRealTimers();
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

  it("keeps waiting while a changed diagram is redrawn over its old picture", async () => {
    vi.useFakeTimers();
    const root = document.createElement("div");
    root.innerHTML =
      '<div data-md-figure="mermaid"><div data-mermaid-state="loading"><svg id="mermaid-3"></svg></div></div>';
    const stage = new ReplyStage(root, { quietMs: 20, timeoutMs: 120 });

    let finished = false;
    const settled = stage.settled().then(() => { finished = true; });
    await Promise.resolve();
    expect(finished).toBe(false);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(120);
    });
    await settled;
    expect(finished).toBe(true);
    vi.useRealTimers();
  });

  it("keeps waiting while a figure is still drawing, up to its cap", async () => {
    vi.useFakeTimers();
    const root = document.createElement("div");
    root.innerHTML =
      '<div data-md-figure="mermaid"><div data-mermaid-state="loading">Rendering diagram...</div></div>';
    const stage = new ReplyStage(root, { quietMs: 20, timeoutMs: 120 });

    const settled = stage.settled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(119);
    });
    let finished = false;
    const afterCap = settled.then(() => {
      finished = true;
    });
    expect(finished).toBe(false);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    await afterCap;
    expect(finished).toBe(true);
  });

  it("keeps waiting while a code block's highlighter has not loaded yet", async () => {
    vi.useFakeTimers();
    const root = document.createElement("div");
    root.innerHTML = '<div data-md-figure="code"></div>';
    const stage = new ReplyStage(root, { quietMs: 20, timeoutMs: 120 });

    const settled = stage.settled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(119);
    });
    let finished = false;
    const afterCap = settled.then(() => {
      finished = true;
    });
    expect(finished).toBe(false);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    await afterCap;
    expect(finished).toBe(true);
    vi.useRealTimers();
  });

  it("marks a one-line code block as a figure before its highlighter arrives", async () => {
    // A slow highlighter chunk used to print a one-line block as nothing:
    // without the mark, the wait above never knew it was coming.
    const { container } = renderInShell(
      <RichMarkdownRenderer content={"```ts\nconst x = 1;\n```"} enableCode />,
    );
    const figure = container.querySelector('[data-md-figure="code"]');
    expect(figure).not.toBeNull();
    await waitFor(() => expect(figure!.querySelector(".md-code-block pre code")).toHaveTextContent("const x = 1;"));
  });
});
