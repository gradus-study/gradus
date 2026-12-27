// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * "Export as PDF" for one reply.
 *
 * The reply is a piece of writing, so the export starts from its Markdown and
 * lays the answer out once for paper. The browser's print engine turns that
 * document into a vector PDF — text that can be selected and searched — from a
 * throwaway iframe, which is also where the pagination lives (`@page` and the
 * page-number margin box). Nothing of the conversation's own chrome comes
 * along, because none of it is ever part of the document.
 *
 * Three objects, one job each: {@link ReplyStage} watches the off-screen render
 * until it is finished, {@link PrintedPage} makes the written document fit for
 * paper, and {@link ReplyPdfExporter} owns the iframe and the one dialog.
 */

/**
 * Light Clarity values. Paper is always light, so the printed page and the
 * diagrams drawn for it share one palette instead of following the screen.
 */
export const PAPER = {
  ink: "#1c1816",
  inkMuted: "#6d645a",
  paper: "#ffffff",
  rule: "#ddd5c5",
  wash: "#f5f2ea",
  accent: "#b0501e",
} as const;

/**
 * The same palette as theme tokens, for the off-screen stage: mermaid reads
 * its colours from the nearest `[data-diagram-palette]` scope, so a diagram
 * drawn for paper keeps dark lines and text on a white sheet.
 */
export const PAPER_TOKENS: Record<string, string> = {
  "--background": PAPER.paper,
  "--card": PAPER.paper,
  "--foreground": PAPER.ink,
  "--border": PAPER.rule,
  "--muted": PAPER.wash,
  "--muted-foreground": PAPER.inkMuted,
};

/** A4 less the template's margins, in CSS pixels at 96 dpi: the printed column. */
export const PAGE = {
  widthPx: Math.round(((210 - 18 * 2) / 25.4) * 96),
  heightPx: Math.round(((297 - 20 - 22) / 25.4) * 96),
} as const;

/** What the printed document says above the reply. */
export interface ReplyPdfRequest {
  /** The reply's title, printed as the document heading. */
  title: string;
  /** The question the reply answers; empty when the turn has none. */
  question: string;
  /** The localized label above the question (“Question”). */
  questionLabel: string;
  /** When the export was asked for. */
  exportedAt: Date;
  /** BCP 47 tag for the document's `lang` and its date. */
  language: string;
}

/** The template: light paper, reading typography, paged media. */
const TEMPLATE_CSS = `
:root {
  color-scheme: light;
  /* Declared here because the printed page carries no app stylesheet. */
  --ink: ${PAPER.ink};
  --ink-muted: ${PAPER.inkMuted};
  --paper: ${PAPER.paper};
  --rule: ${PAPER.rule};
  --wash: ${PAPER.wash};
  --accent: ${PAPER.accent};
  --sans: "Inter Variable", "PingFang SC", "Noto Sans SC Variable", "Microsoft YaHei",
    "Noto Sans CJK SC", "Source Han Sans SC", sans-serif;
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
}

@page {
  size: A4;
  margin: 20mm 18mm 22mm;

  /* Chromium draws this margin box; a browser without margin-box support
     drops the rule and prints without page numbers. */
  @bottom-center {
    content: counter(page) " / " counter(pages);
    font-size: 9pt;
    color: ${PAPER.inkMuted};
  }
}

html,
body {
  margin: 0;
  padding: 0;
  background: var(--paper);
}

body {
  color: var(--ink);
  font-family: var(--sans);
  font-size: 10.5pt;
  line-height: 1.75;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}

/* — the page's own head — */

.tm-print-header {
  margin: 0 0 9mm;
  padding: 0 0 5mm;
  border-bottom: 0.5pt solid var(--rule);
  break-inside: avoid;
}

.tm-print-header h1 {
  margin: 0 0 2mm;
  font-size: 19pt;
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: -0.01em;
}

.tm-print-date {
  margin: 0;
  font-size: 9pt;
  color: var(--ink-muted);
}

.tm-print-question {
  margin: 0 0 8mm;
  padding: 3.5mm 4.5mm;
  border-left: 2.5pt solid var(--accent);
  border-radius: 0 1.5mm 1.5mm 0;
  background: var(--wash);
  break-inside: avoid;
}

.tm-print-label {
  margin: 0 0 1.5mm;
  font-size: 8.5pt;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--ink-muted);
}

.tm-print-ask {
  margin: 0;
  font-size: 11pt;
  line-height: 1.6;
  white-space: pre-wrap;
}

/* — the reply — */

.tm-print-body p {
  margin: 0 0 3.2mm;
  orphans: 2;
  widows: 2;
}

.tm-print-body h1,
.tm-print-body h2,
.tm-print-body h3,
.tm-print-body h4,
.tm-print-body h5,
.tm-print-body h6 {
  margin: 6mm 0 2.5mm;
  font-weight: 600;
  line-height: 1.4;
  break-after: avoid;
  page-break-after: avoid;
}

.tm-print-body h1 { font-size: 16pt; }
.tm-print-body h2 { font-size: 13.5pt; }
.tm-print-body h3 { font-size: 12pt; }
.tm-print-body h4 { font-size: 11pt; }
.tm-print-body h5,
.tm-print-body h6 { font-size: 10.5pt; }

.tm-print-body ul,
.tm-print-body ol {
  margin: 0 0 3.2mm;
  padding-left: 6mm;
}

.tm-print-body li {
  margin: 0 0 1.2mm;
}

.tm-print-body li > p {
  margin: 0;
}

.tm-print-body blockquote {
  margin: 0 0 3.5mm;
  padding-left: 4mm;
  border-left: 2.5pt solid var(--rule);
  color: var(--ink-muted);
}

.tm-print-body details {
  margin: 0 0 3.5mm;
  padding: 2.5mm 3mm;
  border: 0.5pt solid var(--rule);
  border-radius: 1.5mm;
}

.tm-print-body summary {
  font-weight: 600;
}

.tm-print-body hr {
  margin: 6mm 0;
  border: 0;
  border-top: 0.5pt solid var(--rule);
}

.tm-print-body a {
  color: inherit;
  text-decoration: underline;
  text-underline-offset: 0.15em;
}

.tm-print-body strong {
  font-weight: 600;
}

.tm-print-body table {
  width: 100%;
  margin: 0 0 4mm;
  border-collapse: collapse;
  font-size: 9.5pt;
}

.tm-print-body th,
.tm-print-body td {
  padding: 1.6mm 2.2mm;
  border: 0.5pt solid var(--rule);
  text-align: start;
  vertical-align: top;
}

.tm-print-body thead th {
  background: var(--wash);
  font-weight: 600;
}

.tm-print-body tr {
  break-inside: avoid;
  page-break-inside: avoid;
}

.tm-print-body code {
  font-family: var(--mono);
  font-size: 0.92em;
}

.tm-print-body :not(pre) > code {
  padding: 0 1mm;
  border-radius: 1mm;
  background: var(--wash);
}

.tm-print-body pre,
.tm-print-body .md-code-block {
  margin: 0 0 4mm;
  padding: 3mm;
  border: 0.5pt solid var(--rule);
  border-radius: 1.5mm;
  background: var(--wash);
  font-family: var(--mono);
  font-size: 9pt;
  line-height: 1.55;
  /* Long lines wrap on paper: a printed page has no horizontal scroll. */
  white-space: pre-wrap !important;
  overflow: visible !important;
  overflow-wrap: anywhere;
  word-break: break-word;
  break-inside: avoid;
  page-break-inside: avoid;
}

.tm-print-body .md-code-block pre {
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
}

.tm-print-body img {
  display: block;
  max-width: 100%;
  height: auto;
  margin: 0 auto 4mm;
  break-inside: avoid;
  page-break-inside: avoid;
}

/* Diagrams and other figures the renderer centres on screen. */
.tm-print-body [data-md-figure],
.tm-print-body .learning-text-excluded {
  margin: 0 0 4mm;
  text-align: center;
  break-inside: avoid;
  page-break-inside: avoid;
}

/* Sized for figures only. KaTeX's stretchy glyphs are also <svg> — a 400em
   radical sign clamped to the column width with height:auto collapses to an
   invisible sliver — so they keep the geometry katex.css gives them. */
.tm-print-body [data-md-figure] svg {
  max-width: 100%;
  height: auto;
}

.tm-print-body .katex {
  font-size: 1.05em;
}

.tm-print-body .katex-display {
  margin: 4mm 0;
  break-inside: avoid;
  page-break-inside: avoid;
}

/* Set by PrintedPage.fitBlocks for blocks taller than most of a page: those
   may split rather than overflow the sheet. */
.tm-print-body [data-tm-long] {
  break-inside: auto !important;
  page-break-inside: auto !important;
}
`.trim();

/** The font faces the template's own font stack asks for. */
const TEMPLATE_FACES = /^(Inter Variable|Noto Sans SC Variable)$/;

export interface StageWaitOptions {
  /** How long the DOM must stay still before the render counts as finished. */
  quietMs?: number;
  /** The most a stubborn diagram may delay the dialog. */
  timeoutMs?: number;
}

/**
 * The off-screen render of one reply, watched until it is worth printing.
 *
 * Readiness is read off the rendered DOM, never off the Markdown source: the
 * renderer marks its own pending math (`data-md-math`), its figures
 * (`data-md-figure`) and mermaid's state (`data-mermaid-state`), so a fence
 * inside a code block, a `~~~` fence, an indented fence or a `$HOME` in prose
 * cannot be mistaken for work that is still coming. A diagram that failed to
 * draw is finished too — its error card is a result, not a wait.
 */
export class ReplyStage {
  /** A render pass that changes nothing for this long has landed. */
  static readonly quietMs = 300;
  /** A diagram that never draws must not hold the dialog forever. */
  static readonly timeoutMs = 5_000;

  constructor(
    private readonly root: HTMLElement,
    private readonly options: StageWaitOptions = {},
  ) {}

  /** Resolves when nothing is pending and the DOM has stopped moving. */
  async settled(signal?: AbortSignal): Promise<void> {
    if (signal?.aborted) return;
    const quietMs = this.options.quietMs ?? ReplyStage.quietMs;
    const timeoutMs = this.options.timeoutMs ?? ReplyStage.timeoutMs;
    await new Promise<void>((resolve) => {
      let observer: MutationObserver;
      let quiet: ReturnType<typeof setTimeout> | undefined;
      let finished = false;
      const finish = () => {
        if (finished) return;
        finished = true;
        observer.disconnect();
        clearTimeout(quiet);
        clearTimeout(cap);
        signal?.removeEventListener("abort", finish);
        resolve();
      };
      const arm = () => {
        clearTimeout(quiet);
        quiet = setTimeout(() => (this.pending() ? arm() : finish()), quietMs);
      };
      const cap = setTimeout(finish, timeoutMs);
      observer = new MutationObserver(arm);
      observer.observe(this.root, { childList: true, subtree: true, characterData: true, attributes: true });
      signal?.addEventListener("abort", finish, { once: true });
      arm();
    });
  }

  /**
   * The finished body, without the heading ids the on-screen reply owns: two
   * copies of one id in the same document would make anchors ambiguous.
   * Ids inside an SVG stay: mermaid scopes its own <style> by the svg's id
   * (#mermaid-N .node rect {…}) and its markers/defs are referenced by
   * url(#…) — stripping them prints every node as a black box.
   */
  markup(): string {
    const copy = this.root.cloneNode(true) as HTMLElement;
    copy.querySelectorAll("[id]").forEach((element) => {
      if (element.closest("svg")) return;
      element.removeAttribute("id");
    });
    return copy.innerHTML;
  }

  /** KaTeX results, counted as results: an unrenderable formula is one too. */
  mathCount(): number {
    return this.root.querySelectorAll(".katex, .katex-error").length;
  }

  /** True while the renderer still owes the page a pass. */
  private pending(): boolean {
    if (this.root.querySelector('[data-md-math="pending"]')) return true;
    for (const figure of Array.from(this.root.querySelectorAll('[data-md-figure="mermaid"]'))) {
      // A redraw keeps the old picture on screen while marked loading.
      if (figure.querySelector('[data-mermaid-state="loading"]')) return true;
      // Ready or failed; KaTeX's own SVGs live outside these figures.
      if (!figure.querySelector('[data-mermaid-state="ready"], [data-mermaid-state="error"], svg, pre')) return true;
    }
    for (const figure of Array.from(this.root.querySelectorAll('[data-md-figure="code"]'))) {
      if (!figure.querySelector(".md-code-block, pre")) return true;
    }
    return false;
  }
}

/**
 * The document written into the print frame, made fit for paper: screen
 * affordances removed, images eager, dark code panels printed as plain text,
 * and blocks measured at the width they will actually print at.
 */
export class PrintedPage {
  /** Screen controls that have no meaning on a printed sheet. */
  static readonly chrome = [
    "button",
    "[role='button']",
    "[role='status']",
    "[role='toolbar']",
    "[role='menu']",
    "nav",
    "[data-print-skip]",
    ".dt-msg-actions",
    ".dt-popover",
  ].join(", ");

  /** A block taller than this share of a page may split across pages. */
  static readonly longBlockShare = 0.8;
  /** Waiting on a font or a picture must not postpone the dialog forever. */
  static readonly artworkTimeoutMs = 3_000;

  constructor(private readonly doc: Document) {}

  tidy(): void {
    const body = this.doc.querySelector<HTMLElement>(".tm-print-body");
    if (!body) return;
    body.querySelectorAll(PrintedPage.chrome).forEach((element) => element.remove());
    body.querySelectorAll<HTMLImageElement>("img[loading]").forEach((image) => image.removeAttribute("loading"));
    // A sheet of paper cannot be expanded, so a disclosure prints open.
    body.querySelectorAll("details").forEach((details) => details.setAttribute("open", ""));
    this.lightenCode(body);
  }

  /** Fonts and pictures are what a freshly written page can still be waiting on. */
  async artworkReady(win: Window, signal?: AbortSignal): Promise<void> {
    // Reading layout first: a font that nothing has asked for yet is not in
    // document.fonts, so fonts.ready would resolve before the faces load.
    void this.doc.body?.offsetHeight;
    await Promise.race([this.fontsReady(), this.after(PrintedPage.artworkTimeoutMs)]);
    if (signal?.aborted) return;
    await Promise.race([this.imagesReady(), this.after(PrintedPage.artworkTimeoutMs)]);
    await this.frames(win);
  }

  /** Blocks that would overflow a sheet are allowed to break instead. */
  fitBlocks(): void {
    const limit = PAGE.heightPx * PrintedPage.longBlockShare;
    const blocks = this.doc.querySelectorAll<HTMLElement>(
      ".tm-print-body pre, .tm-print-body .md-code-block, .tm-print-body table, " +
        ".tm-print-body [data-md-figure], .tm-print-body .learning-text-excluded",
    );
    for (const block of Array.from(blocks)) {
      if (block.offsetHeight > limit) block.dataset.tmLong = "";
    }
  }

  /** A dark panel would print as a grey brick; its colours come off instead. */
  private lightenCode(body: HTMLElement): void {
    for (const block of Array.from(body.querySelectorAll<HTMLElement>(".md-code-block"))) {
      if (this.isLightColour(block.style.backgroundColor)) continue;
      for (const element of [block, ...Array.from(block.querySelectorAll<HTMLElement>("*"))]) {
        element.style.removeProperty("color");
        element.style.removeProperty("background");
        element.style.removeProperty("background-color");
      }
    }
  }

  /** True for a colour the eye reads as paper rather than ink. */
  private isLightColour(colour: string): boolean {
    const channels = /rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/i.exec(colour);
    if (!channels) return false;
    const [red, green, blue] = channels.slice(1, 4).map(Number);
    return (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255 >= 0.6;
  }

  private fontsReady(): Promise<void> {
    const fonts = (this.doc as Document & { fonts?: FontFaceSet }).fonts;
    return fonts ? fonts.ready.then(() => undefined) : Promise.resolve();
  }

  private imagesReady(): Promise<void> {
    const pending = Array.from(this.doc.images ?? [])
      .filter((image) => !image.complete)
      .map(
        (image) =>
          new Promise<void>((resolve) => {
            image.addEventListener("load", () => resolve(), { once: true });
            image.addEventListener("error", () => resolve(), { once: true });
          }),
      );
    return Promise.all(pending).then(() => undefined);
  }

  private async frames(win: Window | null, count = 2): Promise<void> {
    for (let index = 0; index < count; index += 1) {
      await new Promise<void>((resolve) => {
        const frame = win?.requestAnimationFrame?.bind(win);
        if (frame) frame(() => resolve());
        else setTimeout(resolve, 16);
      });
    }
  }

  private after(ms: number): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }
}

/**
 * Writes the standalone document into a throwaway iframe and opens the one
 * print dialog. An export that is cancelled — the reply unmounted, the reader
 * navigated away — never reaches the dialog and leaves no frame behind.
 */
export class ReplyPdfExporter {
  /** A frame whose dialog never reported back is still dropped eventually. */
  static readonly orphanLifetimeMs = 60_000;

  constructor(private readonly request: ReplyPdfRequest) {}

  async print(body: string, signal?: AbortSignal): Promise<void> {
    if (typeof document === "undefined" || signal?.aborted) return;
    const frame = this.createFrame();
    document.body.appendChild(frame);
    const doc = frame.contentDocument;
    const win = frame.contentWindow;
    if (!doc || !win) {
      frame.remove();
      return;
    }
    try {
      doc.open();
      doc.write(this.markup(body));
      doc.close();
      const page = new PrintedPage(doc);
      page.tidy();
      this.forgetAfterPrint(frame, win);
      await page.artworkReady(win, signal);
      page.fitBlocks();
    } catch {
      frame.remove();
      return;
    }
    // The last moment a cancelled export can still be stopped.
    if (signal?.aborted) {
      frame.remove();
      return;
    }
    this.openPrintDialog(win);
  }

  /** The only place a dialog is asked for, once the document is ready. */
  protected openPrintDialog(win: Window): void {
    try {
      win.focus();
    } finally {
      win.print();
    }
  }

  /** afterprint is the clean end; the timeout is there for browsers without it. */
  private forgetAfterPrint(frame: HTMLIFrameElement, win: Window): void {
    const drop = () => {
      if (frame.isConnected) frame.remove();
    };
    win.addEventListener("afterprint", () => setTimeout(drop, 0), { once: true });
    setTimeout(drop, ReplyPdfExporter.orphanLifetimeMs);
  }

  /**
   * Laid out off-screen at the printed column's width, so every measurement
   * the page makes is the measurement it will print with.
   */
  private createFrame(): HTMLIFrameElement {
    const frame = document.createElement("iframe");
    frame.setAttribute("aria-hidden", "true");
    frame.tabIndex = -1;
    frame.style.cssText =
      `position:fixed;top:0;left:-20000px;width:${PAGE.widthPx}px;height:${PAGE.heightPx}px;border:0;`;
    return frame;
  }

  /** The whole document: template head, page head, question, reply. */
  private markup(body: string): string {
    const question = this.request.question.trim();
    const questionBlock = question
      ? `<section class="tm-print-question"><p class="tm-print-label">${this.escape(
          this.request.questionLabel,
        )}</p><p class="tm-print-ask">${this.escape(question)}</p></section>`
      : "";
    const title = this.escape(this.request.title);
    return [
      "<!doctype html>",
      `<html lang="${this.escape(this.request.language || "en")}">`,
      "<head>",
      '<meta charset="utf-8">',
      `<title>${title}</title>`,
      `<style>${this.styles()}</style>`,
      "</head>",
      '<body><main class="tm-print-document">',
      `<header class="tm-print-header"><h1>${title}</h1>`,
      `<p class="tm-print-date">${this.escape(this.dateLabel())}</p></header>`,
      questionBlock,
      `<article class="tm-print-body">${body}</article>`,
      "</main></body></html>",
    ].join("");
  }

  /**
   * Fonts, KaTeX, then the template. The app's stylesheet is deliberately not
   * among them: the print template is a reading layout of its own and borrows
   * only what the Markdown pipeline cannot draw without.
   */
  private styles(): string {
    const faces = this.cssWhere((rule) => TEMPLATE_FACES.test(this.fontFamily(rule) ?? ""));
    const katex = this.cssWhere((rule) => {
      const family = this.fontFamily(rule);
      if (family) return /^katex/i.test(family);
      const selector = (rule as CSSStyleRule).selectorText;
      return typeof selector === "string" && selector.includes(".katex");
    });
    return [faces, katex, TEMPLATE_CSS].join("\n\n");
  }

  /** The `cssText` of every rule the app has loaded that `keep` accepts. */
  private cssWhere(keep: (rule: CSSRule) => boolean): string {
    const kept: string[] = [];
    for (const sheet of Array.from(document.styleSheets)) {
      let rules: CSSRuleList | null = null;
      try {
        rules = sheet.cssRules;
      } catch {
        // A cross-origin sheet cannot be read; the app's own are same-origin.
        rules = null;
      }
      if (!rules) continue;
      const href = sheet.href;
      const base = href && !href.startsWith("about:") ? href : document.baseURI;
      for (const rule of Array.from(rules)) {
        if (keep(rule)) kept.push(this.inlineUrls(rule, base));
      }
    }
    return kept.join("\n");
  }

  /** The family an `@font-face` rule declares, or null for any other rule. */
  private fontFamily(rule: CSSRule): string | null {
    const text = rule.cssText;
    if (!text.startsWith("@font-face")) return null;
    const match = /font-family:\s*(?:'([^']+)'|"([^"]+)"|([^;]+));/.exec(text);
    return (match?.[1] ?? match?.[2] ?? match?.[3] ?? "").trim() || null;
  }

  /** Font files sit beside their stylesheet; the copy sits in an inline `<style>`. */
  private inlineUrls(rule: CSSRule, base: string): string {
    return rule.cssText.replace(
      /url\((['"]?)([^'")]+)\1\)/g,
      (whole: string, _quote: string, url: string) => {
        if (/^(?:data:|https?:|\/\/)/i.test(url)) return whole;
        try {
          return `url("${new URL(url, base).href}")`;
        } catch {
          return whole;
        }
      },
    );
  }

  /** The export date in the reader's own calendar; never throws. */
  private dateLabel(): string {
    try {
      return new Intl.DateTimeFormat(this.request.language || undefined, { dateStyle: "long" }).format(
        this.request.exportedAt,
      );
    } catch {
      return this.request.exportedAt.toISOString().slice(0, 10);
    }
  }

  private escape(text: string): string {
    return text.replace(
      /[&<>"']/g,
      (character) =>
        ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character] ?? character,
    );
  }
}
